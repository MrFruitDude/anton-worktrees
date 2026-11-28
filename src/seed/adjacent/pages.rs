//! Retain clone extents in a few large, sparsely edited files. Git always
//! materializes the target bytes independently before any selection is made.
use super::{native, provenance, Result};
use anyhow::ensure;
use std::collections::HashMap;
use std::fs::{self, FileTimes};
use std::os::macos::fs::{FileTimesExt, MetadataExt as MacMetadataExt};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{FileExt, MetadataExt};
use std::path::{Path, PathBuf};

pub(super) struct Reserved {
    git: PathBuf,
    clone: PathBuf,
}

fn regular_blobs(tree: &[u8]) -> impl Iterator<Item = (&[u8], &[u8])> {
    tree.split(|b| *b == 0).filter_map(|row| {
        let (meta, path) = row.split_at(row.iter().position(|b| *b == b'\t')?);
        (meta.starts_with(b"100644 blob ") || meta.starts_with(b"100755 blob "))
            .then_some((&path[1..], meta))
    })
}

pub(super) fn reserve(old: &[u8], new: &[u8], root: &Path, stage: &Path) -> Result<Vec<Reserved>> {
    let old: HashMap<_, _> = regular_blobs(old).collect();
    let mut files = Vec::new();
    let mut budget = 64 << 20;
    for (path, meta) in regular_blobs(new) {
        let Some(prev) = old.get(path) else { continue };
        if *prev == meta || prev[..6] != meta[..6] {
            continue;
        }
        let git = root.join(std::ffi::OsStr::from_bytes(path));
        let size = git.symlink_metadata()?.len();
        if !(256 << 10..=16 << 20).contains(&size) || size > budget {
            continue;
        }
        let clone = stage.join(format!("reserved-{}", files.len()));
        native::clonefile(&git, &clone)?;
        files.push(Reserved { git, clone });
        budget -= size;
        if files.len() == 8 {
            break;
        }
    }
    Ok(files)
}

fn shape(m: &fs::Metadata) -> (u32, u32, u32, u64) {
    (m.mode(), m.uid(), m.gid(), m.len())
}

fn simple(m: &fs::Metadata) -> bool {
    m.is_file()
        && m.nlink() == 1
        && m.st_flags() == 0
        && m.mode() & 0o7000 == 0
        && m.blocks() * 512 == m.len().next_multiple_of(4096)
}

fn retain(f: &Reserved) -> Result<bool> {
    let oracle = f.git.symlink_metadata()?;
    let saved = f.clone.symlink_metadata()?;
    if provenance(&f.git)? != provenance(&f.clone)?
        || shape(&oracle) != shape(&saved)
        || !simple(&oracle)
        || !simple(&saved)
    {
        return Ok(false);
    }
    let want = fs::read(&f.git)?;
    let prev = fs::read(&f.clone)?;
    let mut runs: Vec<std::ops::Range<usize>> = Vec::new();
    let mut changed = 0;
    for (i, (a, b)) in prev.chunks(4096).zip(want.chunks(4096)).enumerate() {
        if a == b {
            continue;
        }
        changed += b.len();
        if changed > want.len() / 4 {
            return Ok(false);
        }
        let lo = i * 4096;
        if let Some(last) = runs.last_mut() {
            if last.end == lo {
                last.end += b.len();
                continue;
            }
        }
        runs.push(lo..lo + b.len());
    }
    if runs.is_empty() {
        return Ok(false);
    }
    let out = fs::OpenOptions::new().write(true).open(&f.clone)?;
    for run in runs {
        out.write_all_at(&want[run.clone()], run.start as u64)?;
    }
    ensure!(
        fs::read(&f.clone)? == want,
        "retained file differs from Git"
    );
    out.set_times(
        FileTimes::new()
            .set_created(oracle.created()?)
            .set_accessed(oracle.accessed()?)
            .set_modified(oracle.modified()?),
    )?;
    let after = out.metadata()?;
    ensure!(
        provenance(&f.git)? == provenance(&f.clone)?
            && shape(&after) == shape(&oracle)
            && simple(&after)
            && after.created()? == oracle.created()?
            && after.accessed()? == oracle.accessed()?
            && after.modified()? == oracle.modified()?,
        "retained metadata differs from Git"
    );
    fs::rename(&f.clone, &f.git)?;
    Ok(true)
}

pub(super) fn finish(files: Vec<Reserved>) -> Result<()> {
    for f in files {
        if !retain(&f)? {
            fs::remove_file(f.clone)?;
        }
    }
    Ok(())
}
