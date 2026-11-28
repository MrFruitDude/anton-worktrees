//! Opportunistic sharing between different revisions of the same tracked path.

use super::{dedupe_outcome, identity, open_workfile, path, DedupeOutcome, Roots};
use anyhow::Result;
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use std::{fs::File, os::unix::fs::MetadataExt};

const INDEX_ROWS: usize = 2048;
const MAX_IOCTLS: usize = 128;
const MAX_BYTES: u64 = 16 << 20;
const MAX_RANGE: u64 = 1 << 20;
const MIN_BLOCKS: u64 = 8;
const NEGATIVE_LEAVES: u8 = 32;
const CACHE_RECORDS: i64 = 8192;

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS partial_cursor (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    cursor INTEGER NOT NULL,
    active TEXT
);
CREATE TABLE IF NOT EXISTS partial_cache (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    destination BLOB NOT NULL,
    source BLOB NOT NULL,
    path BLOB NOT NULL,
    stamp TEXT NOT NULL,
    UNIQUE(destination, source, path)
);
";

#[derive(Default, Serialize)]
pub(super) struct Report {
    pub(super) files_checked: usize,
    pub(super) limited: bool,
    index_rows_examined: usize,
    ioctl_calls: usize,
    bytes_submitted: u64,
    bytes_accepted: u64,
    short_files: usize,
    cached_pairs: usize,
    bailed_pairs: usize,
    unavailable_pairs: usize,
}

struct Entry {
    id: i64,
    root: Vec<u8>,
    path: Vec<u8>,
    mode: Vec<u8>,
    blob: Vec<u8>,
}

#[derive(Deserialize, Serialize)]
struct Progress {
    target: i64,
    donor: i64,
    stamp: String,
    offset: u64,
    width: u64,
    accepted: bool,
    misses: u8,
}

struct RangeBudget {
    block: u64,
    bytes: u64,
}

fn donor_candidates(db: &Connection, entry: &Entry) -> Result<Vec<(i64, Vec<u8>)>> {
    // The existing (path, mode, blob, id) index can seek to either side of the
    // tracked object ID. No new index build or lookup in the Git object store.
    let mut donors = Vec::new();
    for sql in [
        "SELECT id,root FROM files WHERE path=? AND mode=? AND blob<? AND id<?
         ORDER BY blob DESC,id DESC LIMIT 2",
        "SELECT id,root FROM files WHERE path=? AND mode=? AND blob>? AND id<?
         ORDER BY blob,id LIMIT 2",
    ] {
        let mut query = db.prepare_cached(sql)?;
        for row in query.query_map(
            params![entry.path, entry.mode, entry.blob, entry.id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )? {
            donors.push(row?);
        }
    }
    Ok(donors)
}

fn remember(db: &Connection, entry: &Entry, donor_root: &[u8], stamp: &str) -> Result<()> {
    db.execute(
        "INSERT OR REPLACE INTO partial_cache(destination,source,path,stamp) VALUES(?,?,?,?)",
        params![entry.root, donor_root, entry.path, stamp],
    )?;
    db.execute(
        "DELETE FROM partial_cache WHERE id<=?",
        [db.last_insert_rowid().saturating_sub(CACHE_RECORDS)],
    )?;
    Ok(())
}

fn compare_ranges(
    source: &File,
    dest: &File,
    end: u64,
    budget: &RangeBudget,
    progress: &mut Progress,
    report: &mut Report,
) -> bool {
    let block = budget.block;
    while progress.offset < end {
        let room = budget.bytes - report.bytes_submitted;
        let length = (end - progress.offset).min(progress.width).min(room) / block * block;
        if length == 0 || report.ioctl_calls >= MAX_IOCTLS {
            return false;
        }

        report.ioctl_calls += 1;
        report.bytes_submitted += length;
        match dedupe_outcome(source, dest, progress.offset, length) {
            Ok(DedupeOutcome::Accepted(bytes)) if bytes > 0 => {
                report.bytes_accepted += bytes;
                if bytes % block != 0 {
                    return true;
                }
                progress.accepted = true;
                progress.offset += bytes;
                progress.width = if bytes < length {
                    bytes
                } else {
                    length.saturating_mul(2).min(MAX_RANGE.max(block))
                };
            }
            Ok(DedupeOutcome::Differs) if length > block => {
                progress.width = (length / block / 2) * block;
            }
            Ok(DedupeOutcome::Differs) => {
                progress.offset += block;
                if !progress.accepted {
                    progress.misses += 1;
                    if progress.misses >= NEGATIVE_LEAVES {
                        report.bailed_pairs += 1;
                        return true;
                    }
                }
            }
            _ => {
                report.unavailable_pairs += 1;
                return true;
            }
        }
    }
    true
}

fn process(
    db: &Connection,
    roots: &Roots,
    entry: &Entry,
    mut donors: Vec<(i64, Vec<u8>)>,
    budget: &RangeBudget,
    saved: Option<Progress>,
    report: &mut Report,
) -> Result<Option<Progress>> {
    let Some(root) = roots.get(&entry.root) else {
        return Ok(None);
    };
    let block = budget.block;
    let relative = path(&entry.path);
    let Some(dest) = open_workfile(path(&entry.root), &root.stamp, relative)? else {
        return Ok(None);
    };
    let dst = dest.metadata()?;
    if dst.len() / block < MIN_BLOCKS {
        report.short_files += 1;
        return Ok(None);
    }
    if let Some(saved) = &saved {
        donors.sort_by_key(|(id, _)| *id != saved.donor);
    }
    for (donor, donor_root) in donors {
        let Some(root) = roots.get(&donor_root) else {
            continue;
        };
        let Some(source) = open_workfile(path(&donor_root), &root.stamp, relative)? else {
            continue;
        };
        let src = source.metadata()?;
        let prefix_blocks = src.len().min(dst.len()) / block;
        if prefix_blocks < MIN_BLOCKS || src.dev() != dst.dev() || src.ino() == dst.ino() {
            continue;
        }
        let stamp = format!("{}:{}", identity(&src), identity(&dst));
        let cached: Option<String> = db
            .query_row(
                "SELECT stamp FROM partial_cache WHERE destination=? AND source=? AND path=?",
                params![entry.root, donor_root, entry.path],
                |row| row.get(0),
            )
            .optional()?;
        if cached.as_deref() == Some(stamp.as_str()) {
            report.cached_pairs += 1;
            return Ok(None);
        }

        let end = prefix_blocks * block;
        let mut progress = saved
            .filter(|progress| {
                progress.target == entry.id
                    && progress.donor == donor
                    && progress.stamp == stamp
                    && progress.offset <= end
                    && progress.offset % block == 0
                    && progress.width >= block
                    && progress.width <= MAX_RANGE.max(block)
                    && progress.misses < NEGATIVE_LEAVES
            })
            .unwrap_or_else(|| Progress {
                target: entry.id,
                donor,
                stamp: stamp.clone(),
                offset: 0,
                width: MAX_RANGE.max(block),
                accepted: false,
                misses: 0,
            });
        if !compare_ranges(&source, &dest, end, budget, &mut progress, report) {
            return Ok(Some(progress));
        }
        // A concurrent edit can invalidate the heuristic, but kernel comparison
        // remains authoritative. Cache only a pair with stable inode metadata.
        if identity(&source.metadata()?) == identity(&src)
            && identity(&dest.metadata()?) == identity(&dst)
        {
            remember(db, entry, &donor_root, &stamp)?;
        }
        return Ok(None);
    }
    Ok(None)
}

pub(super) fn scan(
    db: &Connection,
    roots: &Roots,
    file_budget: usize,
    byte_budget: u64,
    block: u64,
) -> Result<Report> {
    db.execute_batch(SCHEMA)?;
    let (mut cursor, saved): (i64, Option<String>) = db
        .query_row(
            "SELECT cursor,active FROM partial_cursor WHERE id=1",
            [],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .optional()?
        .unwrap_or_default();
    let entries = db
        .prepare_cached("SELECT id,root,path,mode,blob FROM files WHERE id>? ORDER BY id LIMIT ?")?
        .query_map(params![cursor, INDEX_ROWS + 1], |row| {
            Ok(Entry {
                id: row.get(0)?,
                root: row.get(1)?,
                path: row.get(2)?,
                mode: row.get(3)?,
                blob: row.get(4)?,
            })
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let mut report = Report::default();
    if entries.is_empty() {
        return Ok(report);
    }
    let mut active = saved
        .as_deref()
        .and_then(|json| serde_json::from_str::<Progress>(json).ok());
    let budget = RangeBudget {
        block,
        bytes: byte_budget.min(MAX_BYTES),
    };
    report.limited = entries.len() > INDEX_ROWS;
    for entry in entries.into_iter().take(INDEX_ROWS) {
        report.index_rows_examined += 1;
        let donors = donor_candidates(db, &entry)?;
        if donors.is_empty() {
            cursor = entry.id;
            active = None;
            continue;
        }
        if report.files_checked == file_budget
            || budget.bytes - report.bytes_submitted < block
            || report.ioctl_calls >= MAX_IOCTLS
        {
            report.limited = true;
            break;
        }
        report.files_checked += 1;
        active = process(
            db,
            roots,
            &entry,
            donors,
            &budget,
            active.take(),
            &mut report,
        )?;
        if active.is_some() {
            report.limited = true;
            break;
        }
        cursor = entry.id;
    }
    let active = active
        .map(|progress| serde_json::to_string(&progress))
        .transpose()?;
    db.execute(
        "INSERT INTO partial_cursor(id,cursor,active) VALUES(1,?,?)
         ON CONFLICT(id) DO UPDATE SET cursor=excluded.cursor, active=excluded.active
         WHERE partial_cursor.cursor<>excluded.cursor OR partial_cursor.active IS NOT excluded.active",
        params![cursor, active],
    )?;
    Ok(report)
}
