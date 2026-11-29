use anyhow::{bail, Context, Result};
use rusqlite::{params, types::Value, Connection, OptionalExtension};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    ffi::{CString, OsStr},
    fs::{self, DirBuilder, File, Metadata, OpenOptions},
    io::{self, BufRead, BufReader, Read},
    os::{
        fd::{AsRawFd, FromRawFd},
        unix::{
            ffi::OsStrExt,
            fs::{DirBuilderExt, MetadataExt, OpenOptionsExt},
        },
    },
    path::{Component, Path, PathBuf},
    process::{Command, Stdio},
    time::{SystemTime, UNIX_EPOCH},
};

#[cfg(test)]
#[path = "linux_worker/encoded_tests.rs"]
mod encoded_tests;
#[path = "linux_worker/outputs.rs"]
mod outputs;
#[path = "linux_worker/partial.rs"]
mod partial;

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS roots(root BLOB PRIMARY KEY, signature TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS files(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    root BLOB NOT NULL REFERENCES roots(root) ON DELETE CASCADE,
    path BLOB NOT NULL,
    mode BLOB NOT NULL,
    blob BLOB NOT NULL,
    pending INTEGER NOT NULL DEFAULT 1,
    donor INTEGER,
    offset INTEGER NOT NULL DEFAULT 0,
    stamp TEXT,
    UNIQUE(root, path)
);
CREATE INDEX IF NOT EXISTS pending_files ON files(id) WHERE pending=1;
CREATE INDEX IF NOT EXISTS donors ON files(path, mode, blob, id);
CREATE TABLE IF NOT EXISTS last_refresh(time REAL NOT NULL);
";
const OLDER: &str = "EXISTS (SELECT 1 FROM files AS candidate
    WHERE candidate.path=files.path AND candidate.mode=files.mode
    AND candidate.blob=files.blob AND candidate.id<files.id)";
const INSERT: &str = "INSERT INTO files(root,path,mode,blob,pending)
    VALUES (?1,?2,?3,?4,EXISTS (SELECT 1 FROM files WHERE path=?2 AND mode=?3 AND blob=?4))";
const DONE: &str = "UPDATE files SET pending=0,donor=NULL,offset=0,stamp=NULL";
const CHUNK: u64 = 8 * 1024 * 1024;
pub(crate) const LOCATION_ARGS: &[&str] = &[
    "rev-parse",
    "--is-inside-work-tree",
    "--path-format=absolute",
    "--git-common-dir",
];

#[derive(Serialize)]
struct Report {
    worktrees: usize,
    reindexed_worktrees: usize,
    files_checked: usize,
    bytes_submitted: u64,
    bytes_accepted: u64,
    bytes_skipped_mapped_shared: u64,
    partial: partial::Report,
    #[serde(skip_serializing_if = "Option::is_none")]
    bun_outputs: Option<outputs::Report>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    cargo_outputs: BTreeMap<&'static str, outputs::Report>,
    limited: bool,
    status: &'static str,
}

impl Report {
    fn value(mut self, status: &'static str) -> Result<serde_json::Value> {
        self.status = status;
        Ok(serde_json::to_value(self)?)
    }
}

#[derive(PartialEq, Eq)]
struct Stamp {
    mount: u64,
    dev: u64,
    ino: u64,
    uid: u32,
}

/// A pinned, owner-checked worktree root for other native operations that
/// need the worker's no-symlink, no-mount-crossing file resolver.
pub(crate) struct PinnedWorktree {
    directory: File,
    stamp: Stamp,
}

pub(crate) fn pin_worktree(root: &Path) -> Result<Option<PinnedWorktree>> {
    let Some(directory) = optional(root_dir(root))? else {
        return Ok(None);
    };
    let metadata = directory.metadata()?;
    if !metadata.is_dir() || metadata.uid() != uid() {
        return Ok(None);
    }
    let stamp = stamp(&directory)?;
    Ok(Some(PinnedWorktree { directory, stamp }))
}

impl PinnedWorktree {
    pub(crate) fn open_file(&self, relative: &Path) -> Result<Option<File>> {
        open_in_pinned(&self.directory, &self.stamp, relative)
    }
}

pub(crate) fn is_btrfs(file: &File) -> io::Result<bool> {
    let mut info = std::mem::MaybeUninit::<libc::statfs>::uninit();
    if unsafe { libc::fstatfs(file.as_raw_fd(), info.as_mut_ptr()) } != 0 {
        return Err(io::Error::last_os_error());
    }
    // glibc and musl expose f_type with different signedness.
    Ok(i128::from(unsafe { info.assume_init() }.f_type) == i128::from(libc::BTRFS_SUPER_MAGIC))
}

pub(crate) fn btrfs_pair(source: &PinnedWorktree, destination: &PinnedWorktree) -> Result<bool> {
    // Btrfs subvolumes can have different device IDs. The kernel compares the
    // actual files and enforces same-volume compatibility on each submission.
    Ok(is_btrfs(&source.directory).unwrap_or(false)
        && is_btrfs(&destination.directory).unwrap_or(false))
}

struct Root {
    directory: PathBuf,
    admin_key: Vec<u8>,
    stamp: Stamp,
    index: PathBuf,
    signature: String,
}

fn uid() -> u32 {
    unsafe { libc::getuid() }
}

fn mount_id(file: &File) -> Result<u64> {
    let info = fs::read_to_string(format!("/proc/self/fdinfo/{}", file.as_raw_fd()))?;
    Ok(info
        .lines()
        .find_map(|line| line.strip_prefix("mnt_id:"))
        .context("missing mount ID")?
        .trim()
        .parse()?)
}

fn stamp(file: &File) -> Result<Stamp> {
    // One query on the already pinned descriptor carries the same mount ID as
    // fdinfo. Older kernels and restricted processes can still use fdinfo.
    let mask = libc::STATX_MNT_ID | libc::STATX_UID | libc::STATX_INO;
    let mut stat = std::mem::MaybeUninit::<libc::statx>::zeroed();
    let result = unsafe {
        libc::syscall(
            libc::SYS_statx,
            file.as_raw_fd(),
            c"".as_ptr(),
            libc::AT_EMPTY_PATH,
            mask,
            stat.as_mut_ptr(),
        )
    };
    if result == 0 {
        let stat = unsafe { stat.assume_init() };
        if stat.stx_mask & mask == mask {
            return Ok(Stamp {
                mount: stat.stx_mnt_id,
                dev: libc::makedev(stat.stx_dev_major, stat.stx_dev_minor),
                ino: stat.stx_ino,
                uid: stat.stx_uid,
            });
        }
    }
    proc_stamp(file)
}

fn proc_stamp(file: &File) -> Result<Stamp> {
    let m = file.metadata()?;
    Ok(Stamp {
        mount: mount_id(file)?,
        dev: m.dev(),
        ino: m.ino(),
        uid: m.uid(),
    })
}

fn identity(m: &Metadata) -> String {
    let nanos =
        |seconds: i64, fraction: i64| i128::from(seconds) * 1_000_000_000 + i128::from(fraction);
    format!(
        "{}:{}:{}:{}:{}",
        m.dev(),
        m.ino(),
        m.size(),
        nanos(m.mtime(), m.mtime_nsec()),
        nanos(m.ctime(), m.ctime_nsec())
    )
}

fn open_path(dir: i32, path: &Path, flags: i32, resolve: u64) -> io::Result<File> {
    let name = CString::new(path.as_os_str().as_bytes())?;
    let how = [(flags | libc::O_CLOEXEC) as u64, 0, resolve];
    // open_how is three consecutive unsigned 64-bit fields.
    let fd = unsafe {
        libc::syscall(
            libc::SYS_openat2,
            dir,
            name.as_ptr(),
            how.as_ptr(),
            size_of_val(&how),
        )
    };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { File::from_raw_fd(fd as i32) })
}

const NO_SYMLINKS: u64 = 0x04;
const WITHIN_MOUNT: u64 = 0x01 | NO_SYMLINKS | 0x08;

fn missing(error: &io::Error) -> bool {
    matches!(
        error.raw_os_error(),
        Some(
            libc::ENOENT
                | libc::ENOTDIR
                | libc::ELOOP
                | libc::EXDEV
                | libc::EACCES
                | libc::EPERM
                | libc::ESTALE
                | libc::EAGAIN
        )
    )
}

fn optional<T>(result: io::Result<T>) -> io::Result<Option<T>> {
    match result {
        Ok(value) => Ok(Some(value)),
        Err(error) if missing(&error) => Ok(None),
        Err(error) => Err(error),
    }
}

fn root_dir(path: &Path) -> io::Result<File> {
    open_path(
        libc::AT_FDCWD,
        path,
        libc::O_PATH | libc::O_DIRECTORY,
        NO_SYMLINKS,
    )
}

pub(crate) struct CheckoutIdentity {
    directory: File,
    marker: String,
}

impl CheckoutIdentity {
    pub(crate) fn read(root: &Path) -> Option<Self> {
        let directory = root_dir(root).ok()?;
        let marker = Self::marker(&directory).ok()?;
        Some(Self { directory, marker })
    }

    fn marker(directory: &File) -> Result<String> {
        let marker = open_path(
            directory.as_raw_fd(),
            Path::new(".git"),
            libc::O_PATH,
            WITHIN_MOUNT,
        )?;
        Ok(identity(&marker.metadata()?))
    }

    fn matches(&self, directory: &File, current: &Stamp) -> bool {
        stamp(&self.directory).is_ok_and(|original| original == *current)
            && Self::marker(directory).is_ok_and(|marker| marker == self.marker)
    }
}

pub(crate) struct WorktreeLocation<'a> {
    pub checkout: &'a CheckoutIdentity,
    pub root: &'a Path,
    pub common: &'a Path,
    pub inside_worktree: bool,
}

fn reopen(path: &File) -> io::Result<File> {
    OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOATIME | libc::O_NONBLOCK)
        .open(format!("/proc/self/fd/{}", path.as_raw_fd()))
}

fn open_workfile(root: &Path, expected: &Stamp, relative: &Path) -> Result<Option<File>> {
    let Some(dir) = optional(root_dir(root))? else {
        return Ok(None);
    };
    if stamp(&dir)? != *expected {
        return Ok(None);
    }
    open_in_pinned(&dir, expected, relative)
}

fn open_in_pinned(dir: &File, expected: &Stamp, relative: &Path) -> Result<Option<File>> {
    let Some(path) = optional(open_path(
        dir.as_raw_fd(),
        relative,
        libc::O_PATH,
        WITHIN_MOUNT,
    ))?
    else {
        return Ok(None);
    };
    let info = path.metadata()?;
    if !info.is_file()
        || info.uid() != uid()
        || info.dev() != expected.dev
        || info.nlink() != 1
        || info.mode() & 0o7000 != 0
    {
        return Ok(None);
    }
    Ok(optional(reopen(&path))?)
}

fn git_command(git: &Path, root: &Path) -> Command {
    let mut command = Command::new(git);
    command
        .arg("--no-optional-locks")
        .arg("-C")
        .arg(root)
        .stderr(Stdio::null());
    command
}

fn git_output(git: &Path, root: &Path, args: &[&str]) -> Result<Vec<u8>> {
    let output = git_command(git, root).args(args).output()?;
    if !output.status.success() {
        bail!("git {} failed with {}", args.join(" "), output.status);
    }
    Ok(output.stdout)
}

fn path(bytes: &[u8]) -> &Path {
    Path::new(OsStr::from_bytes(bytes))
}

fn normalize(path: &Path) -> PathBuf {
    let mut result = PathBuf::new();
    for component in path.components() {
        if component == Component::ParentDir {
            result.pop();
        } else {
            result.push(component);
        }
    }
    result
}

// Preserve the signature format used by the Python cache, including bytes repr.
fn bytes_repr(bytes: &[u8]) -> String {
    let quote = if bytes.contains(&b'\'') && !bytes.contains(&b'"') {
        b'"'
    } else {
        b'\''
    };
    let mut out = format!("b{}", char::from(quote));
    for &byte in bytes {
        match byte {
            b'\t' => out.push_str("\\t"),
            b'\n' => out.push_str("\\n"),
            b'\r' => out.push_str("\\r"),
            b'\\' => out.push_str("\\\\"),
            b if b == quote => {
                out.push('\\');
                out.push(char::from(b));
            }
            32..=126 => out.push(char::from(byte)),
            b => out.push_str(&format!("\\x{b:02x}")),
        }
    }
    out.push(char::from(quote));
    out
}

fn discover_root(root: &Path, reference: &Stamp, common: &Path) -> Result<Option<Root>> {
    if !root.is_absolute() {
        return Ok(None);
    }
    let Some(dir) = optional(root_dir(root))? else {
        return Ok(None);
    };
    let stamp = stamp(&dir)?;
    if stamp.mount != reference.mount || stamp.dev != reference.dev || stamp.uid != uid() {
        return Ok(None);
    }
    let Some(marker) = optional(open_path(
        dir.as_raw_fd(),
        Path::new(".git"),
        libc::O_PATH,
        WITHIN_MOUNT,
    ))?
    else {
        return Ok(None);
    };
    let info = marker.metadata()?;
    let admin = if info.is_dir() {
        root.join(".git")
    } else if info.is_file() && info.uid() == uid() && info.dev() == stamp.dev {
        let Some(file) = optional(reopen(&marker))? else {
            return Ok(None);
        };
        let mut data = Vec::new();
        file.take(65536).read_to_end(&mut data)?;
        let Some(target) = data
            .strip_suffix(b"\n")
            .unwrap_or(&data)
            .strip_prefix(b"gitdir: ")
        else {
            return Ok(None);
        };
        normalize(&root.join(path(target)))
    } else {
        return Ok(None);
    };
    if admin != common && admin.parent() != Some(common.join("worktrees").as_path()) {
        return Ok(None);
    }
    let index = admin.join("index");
    let Some(pinned) = optional(open_path(libc::AT_FDCWD, &index, libc::O_PATH, NO_SYMLINKS))?
    else {
        return Ok(None);
    };
    let info = pinned.metadata()?;
    if !info.is_file() || info.uid() != uid() {
        return Ok(None);
    }
    let signature = format!(
        "(b'{}', {}, {}, {}):{}:{}",
        stamp.mount,
        stamp.dev,
        stamp.ino,
        stamp.uid,
        bytes_repr(index.as_os_str().as_bytes()),
        identity(&info)
    );
    Ok(Some(Root {
        directory: root.to_owned(),
        admin_key: admin.strip_prefix(common)?.as_os_str().as_bytes().to_vec(),
        stamp,
        index,
        signature,
    }))
}

fn index_worktree(
    db: &Connection,
    git: &Path,
    key: &[u8],
    root: &Root,
    interned: bool,
) -> Result<()> {
    // A sparse index can represent an entire excluded directory with one S record.
    // Older Git accepts the tagged format but may reject --sparse before listing.
    for sparse in [Some("--sparse"), None] {
        let mut command = git_command(git, &root.directory);
        command
            .args(["ls-files", "-t", "--stage", "-z"])
            .args(sparse)
            .env("GIT_INDEX_FILE", &root.index)
            .env("GIT_NO_LAZY_FETCH", "1")
            .env("GIT_ALLOW_PROTOCOL", "");
        let (status, saw_record) = insert_index_entries(db, key, command, interned)?;
        if status.success() {
            break;
        }
        if sparse.is_none() || saw_record || status.code() != Some(129) {
            bail!("git ls-files failed with {status}");
        }
    }
    Ok(())
}

fn insert_index_entries(
    db: &Connection,
    root: &[u8],
    mut command: Command,
    interned: bool,
) -> Result<(std::process::ExitStatus, bool)> {
    let mut insert = db.prepare_cached(INSERT)?;
    let mut names = if interned {
        Some((
            db.prepare_cached("SELECT id FROM path_names WHERE name=?")?,
            db.prepare_cached("INSERT INTO path_names(name) VALUES(?) RETURNING id")?,
        ))
    } else {
        None
    };
    let mut child = command.stdout(Stdio::piped()).spawn()?;
    let mut saw_record = false;
    let mut reader = BufReader::new(child.stdout.take().context("missing Git stdout")?);
    let rows = (|| -> Result<()> {
        let mut row = Vec::new();
        loop {
            row.clear();
            if reader.read_until(0, &mut row)? == 0 {
                break;
            }
            let Some(row) = row.strip_suffix(&[0]) else {
                bail!("unterminated Git index entry")
            };
            saw_record = true;
            // -t prefixes the metadata, never the NUL-delimited pathname.
            let Some(row) = row.strip_prefix(b"H ") else {
                continue;
            };
            let Some(tab) = row.iter().position(|&b| b == b'\t') else {
                continue;
            };
            let name = &row[tab + 1..];
            let mut fields = row[..tab].split(|b| b.is_ascii_whitespace());
            if let (Some(mode @ (b"100644" | b"100755")), Some(blob), Some(b"0"), None) =
                (fields.next(), fields.next(), fields.next(), fields.next())
            {
                if name
                    .split(|&b| b == b'/')
                    .all(|p| !matches!(p, b"" | b"." | b".." | b".git"))
                {
                    if let Some((lookup, add)) = &mut names {
                        let key = match lookup
                            .query_row([name], |row| row.get::<_, i64>(0))
                            .optional()?
                        {
                            Some(key) => key,
                            None => add.query_row([name], |row| row.get(0))?,
                        };
                        insert.execute(params![root, key, mode, blob])?;
                    } else {
                        insert.execute(params![root, name, mode, blob])?;
                    }
                }
            }
        }
        Ok(())
    })();
    drop(reader);
    if rows.is_err() {
        let _ = child.kill();
    }
    let status = child.wait()?;
    rows?;
    Ok((status, saw_record))
}

#[repr(C)]
struct DedupeRange {
    source_offset: u64,
    source_length: u64,
    count: u16,
    reserved1: u16,
    reserved2: u32,
    destination: i64,
    destination_offset: u64,
    bytes_deduped: u64,
    status: i32,
    reserved3: u32,
}

pub(crate) fn dedupe_file(source: &File, dest: &File, length: u64) -> io::Result<u64> {
    dedupe(source, dest, 0, length)
}

fn dedupe(source: &File, dest: &File, offset: u64, length: u64) -> io::Result<u64> {
    Ok(match dedupe_outcome(source, dest, offset, length)? {
        DedupeOutcome::Accepted(bytes) => bytes,
        DedupeOutcome::Differs | DedupeOutcome::Unavailable => 0,
    })
}

enum DedupeOutcome {
    Accepted(u64),
    Differs,
    Unavailable,
}

fn dedupe_outcome(
    source: &File,
    dest: &File,
    offset: u64,
    length: u64,
) -> io::Result<DedupeOutcome> {
    let mut request = DedupeRange {
        source_offset: offset,
        source_length: length,
        count: 1,
        reserved1: 0,
        reserved2: 0,
        destination: i64::from(dest.as_raw_fd()),
        destination_offset: offset,
        bytes_deduped: 0,
        status: 0,
        reserved3: 0,
    };
    // FIDEDUPERANGE compares and shares atomically under the filesystem's locks.
    if unsafe { libc::ioctl(source.as_raw_fd(), 0xc0189436_u32 as _, &mut request) } < 0 {
        let error = io::Error::last_os_error();
        if matches!(
            error.raw_os_error(),
            Some(
                libc::EACCES
                    | libc::EAGAIN
                    | libc::EBUSY
                    | libc::EINVAL
                    | libc::EOPNOTSUPP
                    | libc::EPERM
                    | libc::ESTALE
                    | libc::ETXTBSY
                    | libc::EXDEV
                    | libc::ENOTTY
            )
        ) {
            return Ok(DedupeOutcome::Unavailable);
        }
        return Err(error);
    }
    Ok(match request.status {
        0 => DedupeOutcome::Accepted(request.bytes_deduped.min(length)),
        1 => DedupeOutcome::Differs,
        _ => DedupeOutcome::Unavailable,
    })
}

const FIEMAP_IOCTL: u32 = 0xc020_660b;
const FIEMAP_EXTENT_LAST: u32 = 0x0000_0001;
const FIEMAP_EXTENT_ENCODED: u32 = 0x0000_0008;
const FIEMAP_EXTENT_SHARED: u32 = 0x0000_2000;
const FIEMAP_SAFE_FLAGS: u32 = FIEMAP_EXTENT_LAST | FIEMAP_EXTENT_SHARED;
const FIEMAP_MAX_EXTENTS: usize = 256;

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct FiemapExtent {
    logical: u64,
    physical: u64,
    length: u64,
    reserved64: [u64; 2],
    flags: u32,
    reserved: [u32; 3],
}

#[repr(C)]
struct FiemapBuffer {
    start: u64,
    length: u64,
    flags: u32,
    mapped_extents: u32,
    extent_count: u32,
    reserved: u32,
    extents: [FiemapExtent; FIEMAP_MAX_EXTENTS],
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct Mapping {
    logical: u64,
    physical: u64,
    length: u64,
    raw_length: u64,
    flags: u32,
}

impl Mapping {
    fn encoded(self) -> bool {
        self.flags & FIEMAP_EXTENT_ENCODED != 0
    }

    fn shared(self) -> bool {
        self.flags & FIEMAP_EXTENT_SHARED != 0
    }
}

/// Return a complete, dense map of known extents. The caller must explicitly
/// opt in to encoded extents and cannot use linear address arithmetic on them.
/// Btrfs reports the backing address without the decoded slice offset.
fn mappings(file: &File, size: u64, allow_encoded: bool) -> Option<Vec<Mapping>> {
    if size == 0 {
        return Some(Vec::new());
    }
    mapped_range(file, size, 0, u64::MAX, allow_encoded)
}

fn mapped_range(
    file: &File,
    size: u64,
    start: u64,
    length: u64,
    allow_encoded: bool,
) -> Option<Vec<Mapping>> {
    let end = start.checked_add(length)?.min(size);
    if start >= end {
        return None;
    }
    let require_eof = length == u64::MAX;
    let mut request: FiemapBuffer = unsafe { std::mem::zeroed() };
    request.start = start;
    request.length = length;
    request.extent_count = FIEMAP_MAX_EXTENTS as u32;
    if unsafe { libc::ioctl(file.as_raw_fd(), FIEMAP_IOCTL as _, &mut request) } < 0 {
        return None;
    }
    let count = usize::try_from(request.mapped_extents).ok()?;
    if count == 0 || count > FIEMAP_MAX_EXTENTS {
        return None;
    }
    let mut result = Vec::with_capacity(count);
    let mut cursor = start;
    let safe_flags = FIEMAP_SAFE_FLAGS
        | if allow_encoded {
            FIEMAP_EXTENT_ENCODED
        } else {
            0
        };
    for (index, extent) in request.extents[..count].iter().enumerate() {
        let extent_end = extent.logical.checked_add(extent.length)?;
        let is_last = extent.flags & FIEMAP_EXTENT_LAST != 0;
        let map_end = index + 1 == count;
        if extent.length == 0
            || extent.physical == 0
            || extent.logical > cursor
            || (index != 0 && extent.logical != cursor)
            || extent_end <= cursor
            || extent.logical >= end
            || (extent_end > size && !is_last)
            || extent.flags & !safe_flags != 0
            || (is_last && !map_end)
            || (require_eof && map_end && !is_last)
        {
            return None;
        }
        if extent.flags & FIEMAP_EXTENT_ENCODED == 0 {
            extent.physical.checked_add(extent.length)?;
        }
        result.push(Mapping {
            logical: extent.logical,
            physical: extent.physical,
            // The extent can cover more than the requested range. Preserve
            // that geometry so encoded comparisons cannot confuse slices.
            length: extent_end.min(size) - extent.logical,
            raw_length: extent.length,
            flags: extent.flags,
        });
        cursor = extent_end.min(size);
    }
    (cursor >= end).then_some(result)
}

/// Find bytes that both files report as the same SHARED physical mapping at
/// the same logical offsets. This is advisory: FIEMAP can lag a buffered dirty
/// write. Skipped bytes are never counted as accepted/reclaimed, and every
/// other range still goes through the kernel's atomic equality check.
fn shared_ranges(source: &File, dest: &File, size: u64, block: u64) -> Vec<(u64, u64)> {
    let (Some(source), Some(dest)) = (mappings(source, size, false), mappings(dest, size, false))
    else {
        return Vec::new();
    };
    linear_shared_ranges(&source, &dest, size, block)
}

fn linear_shared_ranges(
    source: &[Mapping],
    dest: &[Mapping],
    size: u64,
    block: u64,
) -> Vec<(u64, u64)> {
    let mut ranges: Vec<(u64, u64)> = Vec::new();
    let (mut left, mut right) = (0, 0);
    while left < source.len() && right < dest.len() {
        let a = source[left];
        let b = dest[right];
        let start = a.logical.max(b.logical);
        let end = (a.logical + a.length).min(b.logical + b.length);
        let a_physical = a.physical.checked_add(start.saturating_sub(a.logical));
        let b_physical = b.physical.checked_add(start.saturating_sub(b.logical));
        if a.shared() && b.shared() && a_physical.is_some() && a_physical == b_physical {
            // FIDEDUPERANGE uses filesystem block granularity. Skip only its
            // aligned interior when FIEMAP reports unusual boundaries.
            let Some(aligned_start) = start
                .checked_add(block - 1)
                .map(|value| value / block * block)
            else {
                continue;
            };
            let aligned_end = if end == size {
                size
            } else {
                end / block * block
            };
            if aligned_start < aligned_end {
                if let Some(last) = ranges
                    .last_mut()
                    .filter(|last| last.0 + last.1 == aligned_start)
                {
                    last.1 += aligned_end - aligned_start;
                } else {
                    ranges.push((aligned_start, aligned_end - aligned_start));
                }
            }
        }
        if a.logical + a.length <= b.logical + b.length {
            left += 1;
        }
        if b.logical + b.length <= a.logical + a.length {
            right += 1;
        }
    }
    ranges
}

type Roots = BTreeMap<Vec<u8>, Root>;

// Legacy queues keep the path as raw Unix bytes. New queues share an integer
// key for every occurrence of the path, including the two file indexes.
fn relative_path(db: &Connection, key: &Value) -> Result<PathBuf> {
    let bytes = match key {
        Value::Blob(bytes) => return Ok(path(bytes).to_owned()),
        Value::Integer(id) => db
            .prepare_cached("SELECT name FROM path_names WHERE id=?")?
            .query_row([id], |row| row.get::<_, Vec<u8>>(0))?,
        _ => bail!("invalid worker path key"),
    };
    Ok(path(&bytes).to_owned())
}

struct Job {
    id: i64,
    root: Vec<u8>,
    path: Value,
    mode: Vec<u8>,
    blob: Vec<u8>,
    donor: Option<i64>,
    offset: u64,
    stamp: Option<String>,
}

fn process(
    db: &Connection,
    roots: &Roots,
    job: &Job,
    report: &mut Report,
    budget: u64,
    block: u64,
) -> Result<bool> {
    let donors = db
        .prepare_cached(
            "SELECT id,root FROM files
        WHERE path=? AND mode=? AND blob=? AND id<? ORDER BY id LIMIT 4",
        )?
        .query_map(params![job.path, job.mode, job.blob, job.id], |row| {
            Ok((row.get::<_, i64>(0)?, row.get::<_, Vec<u8>>(1)?))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    if donors.is_empty() {
        return Ok(true);
    }
    let relative = relative_path(db, &job.path)?;
    let Some(dest) = open_workfile(
        &roots[&job.root].directory,
        &roots[&job.root].stamp,
        &relative,
    )?
    else {
        return Ok(true);
    };
    let dst = dest.metadata()?;
    for (id, root) in donors {
        let Some(source) = open_workfile(&roots[&root].directory, &roots[&root].stamp, &relative)?
        else {
            continue;
        };
        let src = source.metadata()?;
        if (src.dev(), src.ino()) == (dst.dev(), dst.ino()) || src.size() != dst.size() {
            continue;
        }
        let stamp = format!("{}:{}", identity(&src), identity(&dst));
        let mut offset = if job.donor == Some(id) {
            // Older workers could pause an already shared span mid-block.
            job.offset / block * block
        } else {
            0
        };
        if offset != 0 && job.stamp.as_deref() != Some(&stamp) {
            offset = 0;
        }
        let shared = shared_ranges(&source, &dest, dst.size(), block);
        let mut shared_index = 0;
        while offset < dst.size() {
            while shared_index < shared.len()
                && shared[shared_index].0 + shared[shared_index].1 <= offset
            {
                shared_index += 1;
            }
            let work = report
                .bytes_submitted
                .saturating_add(report.bytes_skipped_mapped_shared);
            let remaining_budget = budget.saturating_sub(work);
            if remaining_budget == 0 {
                db.execute(
                    "UPDATE files SET donor=?,offset=?,stamp=? WHERE id=?",
                    params![id, offset, stamp, job.id],
                )?;
                return Ok(false);
            }
            if shared_index < shared.len()
                && shared[shared_index].0 <= offset
                && offset < shared[shared_index].0 + shared[shared_index].1
            {
                let span = shared[shared_index].0 + shared[shared_index].1 - offset;
                let mut length = span.min(CHUNK).min(remaining_budget);
                if length < span {
                    length -= length % block;
                }
                if length > 0 {
                    report.bytes_skipped_mapped_shared += length;
                    offset += length;
                    continue;
                }
            }
            let remaining = dst.size() - offset;
            let until_shared = shared
                .get(shared_index)
                .map(|range| range.0.saturating_sub(offset))
                .unwrap_or(remaining);
            let mut length = CHUNK.min(remaining).min(until_shared).min(remaining_budget);
            if length < remaining {
                length -= length % block;
            }
            if length == 0 {
                db.execute(
                    "UPDATE files SET donor=?,offset=?,stamp=? WHERE id=?",
                    params![id, offset, stamp, job.id],
                )?;
                return Ok(false);
            }
            report.bytes_submitted += length;
            let accepted = dedupe(&source, &dest, offset, length)?;
            if accepted == 0 {
                break;
            }
            report.bytes_accepted += accepted;
            offset += accepted;
        }
        if offset >= dst.size() {
            return Ok(true);
        }
    }
    Ok(true)
}

fn prune(db: &Connection) -> Result<()> {
    db.execute(&format!("{DONE} WHERE pending=1 AND NOT {OLDER}"), [])?;
    Ok(())
}

pub fn scan(
    git: &Path,
    repo: &Path,
    state_dir: &Path,
    max_files: usize,
    max_bytes: u64,
    max_indexes: usize,
) -> Result<serde_json::Value> {
    scan_with_location(
        git,
        repo,
        state_dir,
        max_files,
        max_bytes,
        max_indexes,
        None,
    )
}

pub(crate) fn scan_with_location(
    git: &Path,
    repo: &Path,
    state_dir: &Path,
    max_files: usize,
    max_bytes: u64,
    max_indexes: usize,
    location: Option<WorktreeLocation<'_>>,
) -> Result<serde_json::Value> {
    if max_files == 0 || max_bytes == 0 || max_indexes == 0 {
        bail!("worker budgets must be positive");
    }
    let mut report = Report {
        worktrees: 0,
        reindexed_worktrees: 0,
        files_checked: 0,
        bytes_submitted: 0,
        bytes_accepted: 0,
        bytes_skipped_mapped_shared: 0,
        partial: partial::Report::default(),
        bun_outputs: None,
        cargo_outputs: BTreeMap::new(),
        limited: false,
        status: "idle",
    };
    if !cfg!(any(target_arch = "x86_64", target_arch = "aarch64")) {
        return report.value("unsupported_platform");
    }
    let repo = repo.canonicalize()?;
    // Use an ordinary fd until the filesystem and openat2 support are known.
    let directory = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW)
        .open(&repo)?;
    let reference = stamp(&directory)?;
    if !is_btrfs(&directory)? {
        return report.value("unsupported_filesystem");
    }
    if let Err(error) = open_path(
        directory.as_raw_fd(),
        Path::new("."),
        libc::O_PATH,
        WITHIN_MOUNT,
    ) {
        if matches!(
            error.raw_os_error(),
            Some(libc::ENOSYS | libc::EINVAL | libc::EPERM)
        ) {
            return report.value("unsupported_kernel");
        }
        return Err(error.into());
    }
    let mut stat = std::mem::MaybeUninit::<libc::statvfs>::uninit();
    if unsafe { libc::fstatvfs(directory.as_raw_fd(), stat.as_mut_ptr()) } != 0 {
        return Err(io::Error::last_os_error().into());
    }
    let block = unsafe { stat.assume_init() }.f_frsize;
    if block == 0 || max_bytes < block {
        bail!("byte budget must be at least the filesystem block size ({block})");
    }
    // Reuse only the current maintenance tick's Git query on the same checkout.
    let common = if let Some(location) = location.filter(|location| {
        location.root == repo && location.checkout.matches(&directory, &reference)
    }) {
        anyhow::ensure!(
            location.inside_worktree,
            "path is not inside a Git worktree"
        );
        location.common.to_owned()
    } else {
        let location = git_output(git, &repo, LOCATION_ARGS)?;
        let common = location
            .strip_prefix(b"true\n")
            .context("path is not inside a Git worktree")?;
        path(common.strip_suffix(b"\n").unwrap_or(common)).canonicalize()?
    };
    // Git records each linked worktree under its common directory's worktrees/.
    // Check afresh each tick. Anything but ENOENT follows the normal Git path.
    if common == repo.join(".git")
        && matches!(common.join("worktrees").symlink_metadata(), Err(e) if e.kind() == io::ErrorKind::NotFound)
        && git
            .canonicalize()
            .is_ok_and(|bin| bin == Path::new("/usr/bin/git"))
    {
        report.worktrees = usize::from(discover_root(&repo, &reference, &common)?.is_some());
        return report.value("idle");
    }
    let listing = git_output(git, &repo, &["worktree", "list", "--porcelain", "-z"])?;
    let mut roots = Roots::new();
    let mut order = Vec::new();
    for raw in listing
        .split(|&b| b == 0)
        .filter_map(|field| field.strip_prefix(b"worktree "))
    {
        if let Some(root) = discover_root(path(raw), &reference, &common)? {
            if roots.insert(raw.to_vec(), root).is_none() {
                order.push(raw.to_vec());
            }
        }
    }
    report.worktrees = roots.len();
    if roots.len() < 2 {
        return report.value("idle");
    }
    let cache = state_dir.join("strata-worktree-worker");
    DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(&cache)?;
    let info = cache.symlink_metadata()?;
    if !info.is_dir() || info.uid() != uid() || info.mode() & 0o077 != 0 {
        bail!("worker state directory must be private and user-owned");
    }
    let key = format!("{:x}", Sha256::digest(common.as_os_str().as_bytes()));
    let lock = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(cache.join(format!("{key}.lock")))?;
    if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
        let error = io::Error::last_os_error();
        if error.kind() == io::ErrorKind::WouldBlock {
            return report.value("busy");
        }
        return Err(error.into());
    }
    // A legacy worker expects absolute root paths in its SQLite file. Continue using
    // that file if present. A new enrollment can use Git's shorter admin-directory IDs.
    let legacy_db = cache.join(format!("{key}-v2.sqlite3"));
    let compact_db = cache.join(format!("{key}-v3.sqlite3"));
    let (format_version, db_path) = if legacy_db.try_exists()? {
        (2, legacy_db)
    } else if compact_db.try_exists()? {
        (3, compact_db)
    } else {
        (4, cache.join(format!("{key}-v4.sqlite3")))
    };
    let interned = format_version == 4;
    if format_version >= 3 {
        let mut compact_roots = Roots::new();
        for key in &mut order {
            let root = roots.remove(key).context("missing worktree root")?;
            key.clone_from(&root.admin_key);
            if compact_roots.insert(key.clone(), root).is_some() {
                return report.value("ambiguous_worktree_admin");
            }
        }
        roots = compact_roots;
    }
    let mut db = Connection::open_with_flags(
        db_path,
        rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE
            | rusqlite::OpenFlags::SQLITE_OPEN_CREATE
            | rusqlite::OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    let version = db.query_row("PRAGMA user_version", [], |row| row.get::<_, i64>(0))?;
    if !(version == 0 || version == format_version || (format_version == 2 && version == 1)) {
        return report.value("unsupported_state_version");
    }
    db.execute_batch("PRAGMA foreign_keys=ON")?;
    db.execute_batch(SCHEMA)?;
    let tx = db.transaction()?;
    if interned {
        tx.execute_batch(
            "CREATE TABLE IF NOT EXISTS path_names(
            id INTEGER PRIMARY KEY AUTOINCREMENT, name BLOB NOT NULL UNIQUE)",
        )?;
    }
    match version {
        0 => {
            prune(&tx)?;
            tx.pragma_update(None, "user_version", format_version)?;
        }
        1 => {
            // Sparse configuration lives in each worktree's own Git directory.
            // Ordinary reindexing restores the Python-compatible signatures
            // within the index budget. Freed pages stay in SQLite for reuse.
            // Skip-only nonsparse roots refresh at their next index write.
            let mut stale = tx.prepare_cached("UPDATE roots SET signature='' WHERE root=?")?;
            for (raw, root) in &roots {
                if root
                    .index
                    .parent()
                    .is_some_and(|admin| admin.join("info/sparse-checkout").is_file())
                {
                    stale.execute([raw])?;
                }
            }
            tx.execute_batch("PRAGMA user_version=2")?;
        }
        _ => {}
    }
    let last: Option<f64> = tx
        .query_row("SELECT time FROM last_refresh", [], |row| row.get(0))
        .optional()?;
    let pending: bool = tx.query_row(
        "SELECT EXISTS (SELECT 1 FROM files WHERE pending=1)",
        [],
        |row| row.get(0),
    )?;
    let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs_f64();
    if !pending && last.is_none_or(|last| now - last >= 86400.0) {
        tx.execute(
            &format!("UPDATE files SET pending={OLDER},donor=NULL,offset=0,stamp=NULL"),
            [],
        )?;
        tx.execute("DELETE FROM last_refresh", [])?;
        tx.execute("INSERT INTO last_refresh VALUES(?)", [now])?;
    }
    let known = tx
        .prepare("SELECT root,signature FROM roots")?
        .query_map([], |r| {
            Ok((r.get::<_, Vec<u8>>(0)?, r.get::<_, String>(1)?))
        })?
        .collect::<rusqlite::Result<BTreeMap<_, _>>>()?;
    let mut donors_changed = false;
    for old in known.keys().filter(|old| !roots.contains_key(*old)) {
        tx.execute("DELETE FROM roots WHERE root=?", [old])?;
        donors_changed = true;
    }
    for raw in order {
        let root = &roots[&raw];
        if known.get(&raw) == Some(&root.signature) {
            continue;
        }
        if report.reindexed_worktrees >= max_indexes {
            report.limited = true;
            break;
        }
        donors_changed |= known.contains_key(&raw);
        tx.execute("DELETE FROM roots WHERE root=?", [&raw])?;
        tx.execute(
            "INSERT INTO roots VALUES(?,?)",
            params![raw, root.signature],
        )?;
        index_worktree(&tx, git, &raw, root, interned)?;
        report.reindexed_worktrees += 1;
    }
    if donors_changed {
        if interned {
            // Old partial-cache rows cannot collide with new paths because IDs
            // are never reused. The partial cache is independently size-bounded.
            tx.execute(
                "DELETE FROM path_names WHERE NOT EXISTS
                (SELECT 1 FROM files WHERE files.path=path_names.id)",
                [],
            )?;
        }
        prune(&tx)?;
    }
    let jobs = tx
        .prepare(
            "SELECT id,root,path,mode,blob,donor,offset,stamp
        FROM files WHERE pending=1 ORDER BY id LIMIT ?",
        )?
        .query_map(
            [i64::try_from(max_files.saturating_add(1)).unwrap_or(i64::MAX)],
            |r| {
                Ok(Job {
                    id: r.get(0)?,
                    root: r.get(1)?,
                    path: r.get(2)?,
                    mode: r.get(3)?,
                    blob: r.get(4)?,
                    donor: r.get(5)?,
                    offset: r.get(6)?,
                    stamp: r.get(7)?,
                })
            },
        )?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    for job in jobs.iter().take(max_files) {
        report.files_checked += 1;
        if !process(&tx, &roots, job, &mut report, max_bytes, block)? {
            report.limited = true;
            break;
        }
        tx.execute(&format!("{DONE} WHERE id=?"), [job.id])?;
    }
    report.limited |= jobs.len() > max_files;
    let exact_bytes = report.bytes_submitted + report.bytes_skipped_mapped_shared;
    let mut remaining_bytes = max_bytes.saturating_sub(exact_bytes);
    let mut remaining_files = max_files.saturating_sub(report.files_checked);
    let mut output_files = remaining_files.min(outputs::MAX_FILES);
    let mut output_bytes = remaining_bytes.min(outputs::MAX_BYTES);
    let mut directory_budget = outputs::MAX_DIR_OPS;
    let mut scan_outputs = |layout| -> Result<outputs::Report> {
        let result = outputs::scan(
            &tx,
            &roots,
            output_files,
            output_bytes,
            block,
            layout,
            directory_budget,
        )?;
        output_files -= result.files_checked;
        output_bytes -= result.bytes_used();
        remaining_files -= result.files_checked;
        remaining_bytes -= result.bytes_used();
        directory_budget -= result.directory_operations;
        Ok(result)
    };
    if std::env::var_os("STRATA_BUN_OUTPUTS").as_deref() == Some(OsStr::new("1")) {
        report.bun_outputs = Some(scan_outputs(outputs::Layout::Bun)?);
    }
    if std::env::var_os("STRATA_CARGO_OUTPUTS").as_deref() == Some(OsStr::new("1")) {
        for (name, layout) in [
            ("debug", outputs::Layout::CargoDebug),
            ("release", outputs::Layout::CargoRelease),
            ("debug", outputs::Layout::CargoDebugUnits),
            ("release", outputs::Layout::CargoReleaseUnits),
        ] {
            report
                .cargo_outputs
                .entry(name)
                .or_default()
                .merge(scan_outputs(layout)?);
        }
    }
    if !report.limited {
        report.partial = partial::scan(&tx, &roots, remaining_files, remaining_bytes, block)?;
        report.limited |= report.partial.limited;
    }
    report.limited |= report
        .bun_outputs
        .iter()
        .chain(report.cargo_outputs.values())
        .any(|scan| scan.limited);
    tx.commit()?;
    let status = if report.limited {
        "limited"
    } else if jobs.is_empty()
        && report.partial.files_checked == 0
        && report
            .bun_outputs
            .iter()
            .chain(report.cargo_outputs.values())
            .all(|scan| scan.files_checked == 0)
    {
        "idle"
    } else {
        "complete"
    };
    report.value(status)
}

#[cfg(test)]
mod stamp_tests {
    use super::*;

    #[test]
    fn pinned_descriptors_match_proc_and_distinguish_a_replacement() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("root");
        fs::create_dir(&root).unwrap();
        let old = root_dir(&root).unwrap();
        fs::rename(&root, temp.path().join("moved")).unwrap();
        fs::create_dir(&root).unwrap();
        let new = root_dir(&root).unwrap();
        for fd in [&old, &new, &root_dir(Path::new("/proc")).unwrap()] {
            assert!(stamp(fd).unwrap() == proc_stamp(fd).unwrap());
        }
        assert!(stamp(&old).unwrap() != stamp(&new).unwrap());
    }

    #[test]
    fn maintenance_identity_expires_if_the_git_pointer_changes() {
        let temp = tempfile::tempdir().unwrap();
        let marker = temp.path().join(".git");
        fs::write(&marker, "gitdir: a\n").unwrap();
        let snapshot = CheckoutIdentity::read(temp.path()).unwrap();
        let directory = root_dir(temp.path()).unwrap();
        let current = stamp(&directory).unwrap();
        assert!(snapshot.matches(&directory, &current));
        fs::write(marker, "gitdir: another\n").unwrap();
        assert!(!snapshot.matches(&directory, &current));
    }
}
