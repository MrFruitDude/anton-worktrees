//! Opt-in traversal of independently materialized Bun packages in Git peers.

use super::*;
use serde::Deserialize;
use std::{ffi::CStr, os::fd::IntoRawFd, ptr::NonNull};

const BASE: &str = "node_modules/.bun";
const MIN_FILE: u64 = 64 << 10;
const MAX_BYTES: u64 = 16 << 20;
const MAX_FILE: u64 = MAX_BYTES / MAX_DONORS as u64;
const MAX_FILES: usize = 64;
const MAX_DIR_OPS: usize = 512;
const MAX_DEPTH: usize = 24;
const MAX_DONORS: usize = 4;
const RESCAN_SECONDS: u64 = 3600;
const MAX_STATE: usize = 64 << 10;

#[derive(Default, Serialize)]
pub(super) struct Report {
    pub(super) files_checked: usize,
    pub(super) limited: bool,
    directory_operations: usize,
    bytes_submitted: u64,
    bytes_accepted: u64,
    bytes_skipped_mapped_shared: u64,
}

impl Report {
    pub(super) fn bytes_used(&self) -> u64 {
        self.bytes_submitted + self.bytes_skipped_mapped_shared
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

    fn relative(&self) -> PathBuf {
        let mut pathbuf = PathBuf::from(BASE);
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
        // The first root can only serve as a donor.
        None => roots.iter().nth(1)?,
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

fn compare(
    source: (&Root, &File),
    destination: (&Root, &File),
    relative: &Path,
    size: u64,
    report: &mut Report,
    block: u64,
) -> Result<bool> {
    let ((source, src), (destination, dst)) = (source, destination);
    let src_info = src.metadata()?;
    let dst_info = dst.metadata()?;
    if dst_info.size() != size || src_info.size() != size || src_info.ino() == dst_info.ino() {
        return Ok(false);
    }
    let shared = shared_ranges(src, dst, size, block);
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
    if identity(&fresh_source.metadata()?) != identity(&src_info)
        || identity(&fresh_destination.metadata()?) != identity(&dst_info)
    {
        return Ok(false);
    }

    let mut offset = 0;
    for (start, length) in shared.into_iter().chain([(size, 0)]) {
        if start > offset {
            let span = start - offset;
            report.bytes_submitted += span;
            let accepted = dedupe(&fresh_source, &fresh_destination, offset, span)?;
            report.bytes_accepted += accepted;
            if accepted != span {
                return Ok(false);
            }
        }
        report.bytes_skipped_mapped_shared += length;
        offset = start + length;
    }
    Ok(true)
}

fn check_file(
    destination: (&Root, &PinnedWorktree),
    donors: &[(&Root, PinnedWorktree)],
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
    let mut candidates = Vec::new();
    for (source, pinned) in donors {
        let Some(src) = pinned.open_file(relative)? else {
            continue;
        };
        if src.metadata()?.size() != size {
            continue;
        }
        candidates.push((*source, src));
        if candidates.len() as u64 == budget / size {
            break;
        }
    }
    if candidates.is_empty() {
        return Ok(true);
    }
    // Reserve worst-case work for this entry. Pausing before its first donor
    // prevents a budget stop from repeatedly starting at the same failed donor.
    if size * candidates.len() as u64 > budget - report.bytes_used() {
        return Ok(false);
    }
    report.files_checked += 1;
    for (source, src) in candidates {
        if compare(
            (source, &src),
            (destination, &dst),
            relative,
            size,
            report,
            block,
        )? {
            break;
        }
    }
    Ok(true)
}

pub(super) fn scan(
    db: &Connection,
    roots: &Roots,
    files: usize,
    bytes: u64,
    block: u64,
) -> Result<Report> {
    let mut report = Report::default();
    if files == 0 || bytes < MIN_FILE {
        return Ok(report);
    }
    db.execute_batch(
        "CREATE TABLE IF NOT EXISTS bun_cursor (
            id INTEGER PRIMARY KEY CHECK (id=1), state BLOB, next_scan INTEGER NOT NULL
        )",
    )?;
    let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
    let (saved, next_scan): (Option<Vec<u8>>, u64) = db
        .query_row(
            "SELECT CASE WHEN length(state)<=? THEN state END, next_scan FROM bun_cursor WHERE id=1",
            [MAX_STATE],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .optional()?
        .unwrap_or_default();
    if now < next_scan && next_scan - now <= RESCAN_SECONDS {
        return Ok(report);
    }
    let saved: Option<Cursor> = saved.and_then(|data| serde_json::from_slice(&data).ok());
    let mut cursor = saved
        .filter(Cursor::valid)
        .or_else(|| next_root(roots, None));
    let mut stream = None;
    let mut pinned_destination = None;
    let mut donors = Vec::new();
    let budget = bytes.min(MAX_BYTES);
    while let Some(current) = &mut cursor {
        if report.directory_operations >= MAX_DIR_OPS
            || report.files_checked >= files.min(MAX_FILES)
        {
            break;
        }
        if current.frames.is_empty() || !roots.contains_key(&current.destination) {
            cursor = next_root(roots, Some(current));
            pinned_destination = None;
            donors.clear();
            continue;
        }
        let destination = &roots[&current.destination];
        if pinned_destination.is_none() {
            report.directory_operations += 1;
            donors.clear();
            pinned_destination = pin_worktree(&destination.directory)?
                .filter(|root| root.stamp == destination.stamp);
            for (_, candidate) in roots
                .range::<Vec<u8>, _>(..&current.destination)
                .rev()
                .take(MAX_DONORS)
            {
                if let Some(pinned) =
                    pin_worktree(&candidate.directory)?.filter(|root| root.stamp == candidate.stamp)
                {
                    donors.push((candidate, pinned));
                }
            }
            if pinned_destination.is_none() || donors.is_empty() {
                current.frames.clear();
            }
            continue;
        }
        let relative = current.relative();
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
            && !check_file(
                (
                    destination,
                    pinned_destination.as_ref().expect("pinned destination"),
                ),
                &donors,
                &relative.join(path(&name)),
                &mut report,
                budget,
                block,
            )?
        {
            break;
        }
        frame.cookie = cookie;
        if matches!(kind, libc::DT_DIR | libc::DT_UNKNOWN) && current.frames.len() < MAX_DEPTH {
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
            db.execute("INSERT OR REPLACE INTO bun_cursor VALUES (1, ?, 0)", [data])?;
            return Ok(report);
        }
    }
    report.limited = false;
    db.execute(
        "INSERT OR REPLACE INTO bun_cursor VALUES (1, NULL, ?)",
        [now + RESCAN_SECONDS],
    )?;
    Ok(report)
}
