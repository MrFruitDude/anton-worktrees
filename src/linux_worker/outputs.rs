//! Bounded scans of opt-in generated files in registered Git worktrees.

use super::*;
use serde::Deserialize;
use std::{ffi::CStr, os::fd::IntoRawFd, ptr::NonNull};

#[derive(Clone, Copy)]
pub(super) enum Layout {
    Bun,
    CargoDebug,
    CargoRelease,
}

impl Layout {
    fn root(self) -> &'static str {
        match self {
            Self::Bun => "node_modules/.bun",
            Self::CargoDebug => "target/debug/deps",
            Self::CargoRelease => "target/release/deps",
        }
    }

    fn accepts(self, name: &[u8]) -> bool {
        matches!(self, Self::Bun) || name.ends_with(b".rlib") || name.ends_with(b".rmeta")
    }

    fn cursor(self) -> (&'static str, i32) {
        match self {
            Self::Bun => ("bun_cursor", 1),
            Self::CargoDebug => ("cargo_artifact_cursor", 1),
            Self::CargoRelease => ("cargo_artifact_cursor", 2),
        }
    }
}

const MIN_FILE: u64 = 64 << 10;
pub(super) const MAX_BYTES: u64 = 16 << 20;
const MAX_FILE: u64 = MAX_BYTES / MAX_DONORS as u64;
pub(super) const MAX_FILES: usize = 64;
pub(super) const MAX_DIR_OPS: usize = 512;
const MAX_DEPTH: usize = 24;
const MAX_DONORS: usize = 4;
const RESCAN_SECONDS: u64 = 3600;
const MAX_STATE: usize = 64 << 10;
const MAX_HINTS: i64 = 8192;
const MAX_VERIFIED_PAIRS: i64 = 8192;
const VERIFIED_PAIR_SECONDS: u64 = 2 * RESCAN_SECONDS;
const MAX_DONOR_KEY_BYTES: usize = 512;

fn boot_id(value: &str) -> Option<&str> {
    let id = value.strip_suffix('\n')?;
    let valid = id.len() == 36
        && id.as_bytes()[14] == b'4'
        && matches!(id.as_bytes()[19], b'8' | b'9' | b'a' | b'b')
        && id.bytes().enumerate().all(|(index, byte)| {
            if matches!(index, 8 | 13 | 18 | 23) {
                byte == b'-'
            } else {
                byte.is_ascii_hexdigit()
            }
        });
    valid.then_some(id)
}

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS bun_cursor (
    id INTEGER PRIMARY KEY CHECK (id=1), state BLOB, next_scan INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS bun_hints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path_hash BLOB NOT NULL CHECK (length(path_hash)=32),
    size INTEGER NOT NULL,
    donor BLOB NOT NULL CHECK (length(donor)<=512),
    UNIQUE(path_hash, size, donor)
);
CREATE INDEX IF NOT EXISTS bun_hint_lookup ON bun_hints(path_hash, size, id DESC);
CREATE TABLE IF NOT EXISTS bun_verified_pairs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slot BLOB NOT NULL UNIQUE CHECK (length(slot)=32),
    pair BLOB NOT NULL CHECK (length(pair)=32),
    verified_at INTEGER NOT NULL
);
";

#[derive(Default, Serialize)]
pub(super) struct Report {
    pub(super) files_checked: usize,
    pub(super) limited: bool,
    pub(super) directory_operations: usize,
    donor_checks: usize,
    hint_matches: usize,
    hints_added: usize,
    bytes_submitted: u64,
    bytes_accepted: u64,
    bytes_skipped_mapped_shared: u64,
    bytes_skipped_verified_pair: u64,
    ioctl_calls: usize,
}

impl Report {
    pub(super) fn bytes_used(&self) -> u64 {
        self.bytes_submitted + self.bytes_skipped_mapped_shared + self.bytes_skipped_verified_pair
    }
}

#[derive(Deserialize, Serialize)]
struct Frame {
    name: Vec<u8>,
    identity: String,
    cookie: libc::c_long,
}

impl Frame {
    fn new(name: Vec<u8>) -> Self {
        Self {
            name,
            identity: String::new(),
            cookie: 0,
        }
    }
}

#[derive(Deserialize, Serialize)]
struct Cursor {
    destination: Vec<u8>,
    frames: Vec<Frame>,
}

fn valid_name(name: &[u8]) -> bool {
    !name.is_empty()
        && name.len() <= 255
        && name != b"."
        && name != b".."
        && !name.contains(&b'/')
        && !name.contains(&0)
}

impl Cursor {
    fn valid(&self) -> bool {
        self.frames.first().is_some_and(|base| base.name.is_empty())
            && self.frames.len() <= MAX_DEPTH
            && self.frames.iter().skip(1).all(|f| valid_name(&f.name))
    }

    fn relative(&self, layout: Layout) -> PathBuf {
        let mut pathbuf = PathBuf::from(layout.root());
        for frame in &self.frames[1..] {
            pathbuf.push(path(&frame.name));
        }
        pathbuf
    }
}

fn next_root(roots: &Roots, previous: Option<&Cursor>) -> Option<Cursor> {
    use std::ops::Bound::{Excluded, Unbounded};
    let destination = match previous {
        Some(previous) => roots
            .range::<Vec<u8>, _>((Excluded(&previous.destination), Unbounded))
            .next()?,
        None => roots.iter().next()?,
    };
    Some(Cursor {
        destination: destination.0.clone(),
        frames: vec![Frame::new(Vec::new())],
    })
}

struct Directory(NonNull<libc::DIR>);

impl Drop for Directory {
    fn drop(&mut self) {
        unsafe { libc::closedir(self.0.as_ptr()) };
    }
}

impl Directory {
    fn open(root: &PinnedWorktree, relative: &Path, frame: &mut Frame) -> Result<Option<Self>> {
        let Some(file) = optional(open_path(
            root.directory.as_raw_fd(),
            relative,
            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOATIME | libc::O_NONBLOCK,
            WITHIN_MOUNT,
        ))?
        else {
            return Ok(None);
        };
        let metadata = file.metadata()?;
        if metadata.uid() != uid() || metadata.dev() != root.stamp.dev {
            return Ok(None);
        }
        let current = identity(&metadata);
        if current != frame.identity {
            frame.identity = current;
            frame.cookie = 0;
        }
        let fd = file.into_raw_fd();
        let Some(directory) = NonNull::new(unsafe { libc::fdopendir(fd) }) else {
            let error = io::Error::last_os_error();
            unsafe { libc::close(fd) };
            return Err(error.into());
        };
        if frame.cookie != 0 {
            unsafe { libc::seekdir(directory.as_ptr(), frame.cookie) };
        }
        Ok(Some(Self(directory)))
    }

    fn next(&mut self) -> io::Result<Option<(Vec<u8>, u8, libc::c_long)>> {
        // readdir returns null at EOF and leaves errno unchanged.
        unsafe {
            *libc::__errno_location() = 0;
            let entry = libc::readdir(self.0.as_ptr());
            if entry.is_null() {
                let error = io::Error::last_os_error();
                return if error.raw_os_error() == Some(0) {
                    Ok(None)
                } else {
                    Err(error)
                };
            }
            let name = CStr::from_ptr((*entry).d_name.as_ptr()).to_bytes().to_vec();
            let cookie = libc::telldir(self.0.as_ptr());
            Ok(Some((name, (*entry).d_type, cookie)))
        }
    }
}

struct PairMemo<'a> {
    db: &'a Connection,
    path_hash: &'a [u8],
    destination_key: &'a [u8],
    now: u64,
    boot_id: Option<&'a str>,
}

impl PairMemo<'_> {
    fn slot(&self) -> [u8; 32] {
        let mut hash = Sha256::new();
        hash.update(self.path_hash);
        hash.update(self.destination_key);
        hash.finalize().into()
    }

    fn contains(&self, slot: &[u8], pair: &[u8]) -> Result<bool> {
        Ok(self
            .db
            .prepare_cached(
                "SELECT EXISTS (SELECT 1 FROM bun_verified_pairs WHERE slot=?1 AND pair=?2
               AND verified_at BETWEEN ?3 AND ?4)",
            )?
            .query_row(
                params![
                    slot,
                    pair,
                    self.now.saturating_sub(VERIFIED_PAIR_SECONDS),
                    self.now
                ],
                |row| row.get(0),
            )?)
    }

    fn remember(&self, slot: &[u8], pair: &[u8]) -> Result<()> {
        self.db.prepare_cached(
            "INSERT OR REPLACE INTO bun_verified_pairs(slot,pair,verified_at) VALUES (?1,?2,?3)",
        )?.execute(params![slot, pair, self.now])?;
        self.db
            .prepare_cached("DELETE FROM bun_verified_pairs WHERE id<=?")?
            .execute([self
                .db
                .last_insert_rowid()
                .saturating_sub(MAX_VERIFIED_PAIRS)])?;
        Ok(())
    }
}

fn pair_digest(
    boot_id: &str,
    source: &Stamp,
    destination: &Stamp,
    src_identity: &str,
    dst_identity: &str,
) -> [u8; 32] {
    let mut hash = Sha256::new();
    hash.update(boot_id.as_bytes());
    for root in [source, destination] {
        hash.update(root.mount.to_le_bytes());
        hash.update(root.dev.to_le_bytes());
        hash.update(root.ino.to_le_bytes());
    }
    hash.update(src_identity.as_bytes());
    hash.update([0]);
    hash.update(dst_identity.as_bytes());
    hash.finalize().into()
}

fn compare(
    source: (&Root, &File),
    destination: (&Root, &File),
    relative: &Path,
    size: u64,
    report: &mut Report,
    block: u64,
    memo: &PairMemo<'_>,
) -> Result<bool> {
    let ((source, src), (destination, dst)) = (source, destination);
    let src_info = src.metadata()?;
    let dst_info = dst.metadata()?;
    if dst_info.size() != size || src_info.size() != size || src_info.ino() == dst_info.ino() {
        return Ok(false);
    }
    let mut shared = Vec::new();
    let mut encoded_pair = false;
    let mut encoded_shared = false;
    if let (Some(src_map), Some(dst_map)) = (mappings(src, size, true), mappings(dst, size, true)) {
        encoded_pair = src_map.iter().all(|m| m.encoded()) && dst_map.iter().all(|m| m.encoded());
        if encoded_pair {
            encoded_shared = src_map == dst_map && src_map.iter().all(|m| m.shared());
        } else if !src_map.iter().chain(&dst_map).any(|m| m.encoded()) {
            shared = linear_shared_ranges(&src_map, &dst_map, size, block);
        }
    }
    // Check the names again after FIEMAP. The fresh file descriptors must
    // still identify the observed files before asking the kernel to compare.
    let Some(fresh_source) = open_workfile(&source.directory, &source.stamp, relative)? else {
        return Ok(false);
    };
    let Some(fresh_destination) =
        open_workfile(&destination.directory, &destination.stamp, relative)?
    else {
        return Ok(false);
    };
    let src_identity = identity(&src_info);
    let dst_identity = identity(&dst_info);
    if identity(&fresh_source.metadata()?) != src_identity
        || identity(&fresh_destination.metadata()?) != dst_identity
    {
        return Ok(false);
    }

    let key = memo.boot_id.filter(|_| encoded_pair).map(|boot_id| {
        (
            memo.slot(),
            pair_digest(
                boot_id,
                &source.stamp,
                &destination.stamp,
                &src_identity,
                &dst_identity,
            ),
        )
    });
    if let Some((slot, pair)) = key.as_ref() {
        // Compressed FIEMAP omits decoded offsets. Layout equality is usable
        // here only alongside the earlier kernel check for this exact pair.
        if encoded_shared && memo.contains(slot, pair)? {
            report.bytes_skipped_verified_pair += size;
            return Ok(true);
        }
    }
    let mut offset = 0;
    for (start, length) in shared.into_iter().chain([(size, 0)]) {
        if start > offset {
            let span = start - offset;
            report.bytes_submitted += span;
            report.ioctl_calls += 1;
            let accepted = dedupe(&fresh_source, &fresh_destination, offset, span)?;
            report.bytes_accepted += accepted;
            if accepted != span {
                return Ok(false);
            }
        }
        report.bytes_skipped_mapped_shared += length;
        offset = start + length;
    }
    // A complete encoded pair reaches here only after one full comparison.
    // Preserve the pre-comparison identity only if both fds still match.
    if let Some((slot, pair)) = key {
        if identity(&fresh_source.metadata()?) == src_identity
            && identity(&fresh_destination.metadata()?) == dst_identity
        {
            memo.remember(&slot, &pair)?;
        }
    }
    Ok(true)
}

struct DonorLookup<'a> {
    db: &'a Connection,
    roots: &'a Roots,
    destination_key: &'a Vec<u8>,
    now: u64,
    boot_id: Option<&'a str>,
}

impl DonorLookup<'_> {
    fn candidates(&self, hash: &[u8], size: u64, max: usize) -> Result<Vec<(&Root, bool)>> {
        let hints = self
            .db
            .prepare_cached(
                "SELECT donor FROM bun_hints
                 WHERE path_hash=? AND size=? AND donor<?
                 ORDER BY id DESC LIMIT ?",
            )?
            .query_map(
                params![hash, size, self.destination_key, MAX_DONORS as i64],
                |row| row.get::<_, Vec<u8>>(0),
            )?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        let mut candidates = Vec::with_capacity(max);
        for key in hints {
            if let Some(root) = self.roots.get(&key) {
                candidates.push((root, true));
                if candidates.len() == max {
                    return Ok(candidates);
                }
            }
        }
        for (_, root) in self
            .roots
            .range::<Vec<u8>, _>(..self.destination_key)
            .rev()
            .take(max)
        {
            if candidates
                .iter()
                .any(|(prior, _)| prior.admin_key == root.admin_key)
            {
                continue;
            }
            candidates.push((root, false));
            if candidates.len() == max {
                break;
            }
        }
        Ok(candidates)
    }

    fn remember(&self, hash: &[u8], size: u64, report: &mut Report) -> Result<()> {
        if self.destination_key.len() > MAX_DONOR_KEY_BYTES {
            return Ok(());
        }
        let added = self
            .db
            .prepare_cached(
                "INSERT INTO bun_hints(path_hash,size,donor)
             SELECT ?1,?2,?3 WHERE NOT EXISTS (
                 SELECT 1 FROM bun_hints WHERE path_hash=?1 AND size=?2 AND donor=?3
             )",
            )?
            .execute(params![hash, size, self.destination_key])?;
        if added != 0 {
            report.hints_added += added;
            self.db
                .prepare_cached("DELETE FROM bun_hints WHERE id<=?")?
                .execute([self.db.last_insert_rowid().saturating_sub(MAX_HINTS)])?;
        }
        Ok(())
    }
}

fn check_file(
    destination: (&Root, &PinnedWorktree),
    lookup: &DonorLookup<'_>,
    relative: &Path,
    report: &mut Report,
    budget: u64,
    block: u64,
) -> Result<bool> {
    let (destination, pinned) = destination;
    let Some(dst) = pinned.open_file(relative)? else {
        return Ok(true);
    };
    let size = dst.metadata()?.size();
    if !(MIN_FILE..=MAX_FILE.min(budget)).contains(&size) {
        return Ok(true);
    }
    let hash = Sha256::digest(relative.as_os_str().as_bytes());
    let max = MAX_DONORS.min((budget / size) as usize);
    let candidates = lookup.candidates(&hash, size, max)?;
    // Reserve worst-case work so a paused entry can make progress in one pass.
    if size * candidates.len() as u64 > budget - report.bytes_used() {
        return Ok(false);
    }
    report.files_checked += 1;
    let memo = PairMemo {
        db: lookup.db,
        path_hash: &hash,
        destination_key: lookup.destination_key,
        now: lookup.now,
        boot_id: lookup.boot_id,
    };
    for (source, is_hint) in candidates {
        report.donor_checks += 1;
        let Some(src) = open_workfile(&source.directory, &source.stamp, relative)? else {
            continue;
        };
        if compare(
            (source, &src),
            (destination, &dst),
            relative,
            size,
            report,
            block,
            &memo,
        )? {
            report.hint_matches += usize::from(is_hint);
            return Ok(true);
        }
    }
    lookup.remember(&hash, size, report)?;
    Ok(true)
}

pub(super) fn scan(
    db: &Connection,
    roots: &Roots,
    files: usize,
    bytes: u64,
    block: u64,
    layout: Layout,
    directory_budget: usize,
) -> Result<Report> {
    let mut report = Report::default();
    if files == 0 || bytes < MIN_FILE {
        return Ok(report);
    }
    db.execute_batch(SCHEMA)?;
    if !matches!(layout, Layout::Bun) {
        db.execute_batch(
            "CREATE TABLE IF NOT EXISTS cargo_artifact_cursor (
            id INTEGER PRIMARY KEY, state BLOB, next_scan INTEGER NOT NULL
        )",
        )?;
    }
    let (table, cursor_id) = layout.cursor();
    let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
    let (saved, next_scan): (Option<Vec<u8>>, u64) = db
        .query_row(
            &format!("SELECT CASE WHEN length(state)<=? THEN state END, next_scan FROM {table} WHERE id=?"),
            params![MAX_STATE, cursor_id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .optional()?
        .unwrap_or_default();
    if now < next_scan && next_scan - now <= RESCAN_SECONDS {
        return Ok(report);
    }
    // Revalidate copied state or a restarted host. The memo needs a verified
    // identity from this kernel boot even if mount IDs and inodes are reused.
    let boot = fs::read_to_string("/proc/sys/kernel/random/boot_id").ok();
    let boot_id = boot.as_deref().and_then(boot_id);
    let saved: Option<Cursor> = saved.and_then(|data| serde_json::from_slice(&data).ok());
    let mut cursor = saved
        .filter(|cursor| {
            cursor.valid() && (matches!(layout, Layout::Bun) || cursor.frames.len() == 1)
        })
        .or_else(|| next_root(roots, None));
    let mut stream = None;
    let mut pinned_destination = None;
    let budget = bytes.min(MAX_BYTES);
    while let Some(current) = &mut cursor {
        if report.directory_operations >= directory_budget
            || report.files_checked >= files.min(MAX_FILES)
        {
            break;
        }
        if current.frames.is_empty() || !roots.contains_key(&current.destination) {
            cursor = next_root(roots, Some(current));
            pinned_destination = None;
            continue;
        }
        let destination = &roots[&current.destination];
        if pinned_destination.is_none() {
            report.directory_operations += 1;
            pinned_destination = pin_worktree(&destination.directory)?
                .filter(|root| root.stamp == destination.stamp);
            if pinned_destination.is_none() {
                current.frames.clear();
            }
            continue;
        }
        let relative = current.relative(layout);
        let frame = current.frames.last_mut().expect("active frame");
        report.directory_operations += 1;
        let Some(directory) = stream.as_mut() else {
            stream = Directory::open(
                pinned_destination.as_ref().expect("pinned destination"),
                &relative,
                frame,
            )?;
            if stream.is_none() {
                current.frames.pop();
            }
            continue;
        };
        let Some((name, kind, cookie)) = directory.next()? else {
            current.frames.pop();
            stream = None;
            continue;
        };
        if !valid_name(&name) || relative.as_os_str().as_bytes().len() + name.len() >= 4095 {
            frame.cookie = cookie;
            continue;
        }
        if matches!(kind, libc::DT_REG | libc::DT_UNKNOWN)
            && layout.accepts(&name)
            && !check_file(
                (
                    destination,
                    pinned_destination.as_ref().expect("pinned destination"),
                ),
                &DonorLookup {
                    db,
                    roots,
                    destination_key: &current.destination,
                    now,
                    boot_id,
                },
                &relative.join(path(&name)),
                &mut report,
                budget,
                block,
            )?
        {
            break;
        }
        frame.cookie = cookie;
        if matches!(layout, Layout::Bun)
            && matches!(kind, libc::DT_DIR | libc::DT_UNKNOWN)
            && current.frames.len() < MAX_DEPTH
        {
            current.frames.push(Frame::new(name));
            stream = None;
        }
    }
    // A completed root may be the last item at the operation boundary.
    if let Some(current) = &cursor {
        if current.frames.is_empty() {
            cursor = next_root(roots, Some(current));
        }
    }
    report.limited = cursor.is_some();
    if let Some(cursor) = cursor {
        let data = serde_json::to_vec(&cursor)?;
        if data.len() <= MAX_STATE {
            db.execute(
                &format!("INSERT OR REPLACE INTO {table} VALUES (?, ?, 0)"),
                params![cursor_id, data],
            )?;
            return Ok(report);
        }
    }
    report.limited = false;
    db.execute(
        &format!("INSERT OR REPLACE INTO {table} VALUES (?, NULL, ?)"),
        params![cursor_id, now + RESCAN_SECONDS],
    )?;
    Ok(report)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prior_boot_cannot_match_a_verified_pair() -> Result<()> {
        let previous = boot_id("00000000-0000-4000-8000-000000000001\n").unwrap();
        let current = boot_id("00000000-0000-4000-8000-000000000002\n").unwrap();
        assert!(boot_id("00000000-0000-0000-0000-000000000000\n").is_none());
        assert!(boot_id("").is_none());

        let stamp = Stamp {
            mount: 1,
            dev: 2,
            ino: 3,
            uid: 4,
        };
        let digest = |boot| pair_digest(boot, &stamp, &stamp, "source", "destination");
        let db = Connection::open_in_memory()?;
        db.execute_batch(SCHEMA)?;
        let memo = PairMemo {
            db: &db,
            path_hash: &[0; 32],
            destination_key: b"worktree",
            now: 1,
            boot_id: Some(current),
        };
        let slot = memo.slot();
        memo.remember(&slot, &digest(previous))?;
        assert!(!memo.contains(&slot, &digest(current))?);
        memo.remember(&slot, &digest(current))?;
        assert!(memo.contains(&slot, &digest(current))?);
        assert!(!memo.contains(&slot, &digest(previous))?);
        Ok(())
    }
}
