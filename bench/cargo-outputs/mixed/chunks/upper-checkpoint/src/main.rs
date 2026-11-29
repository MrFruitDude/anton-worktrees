use anyhow::{bail, ensure, Context, Result};
use serde::Deserialize;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Cursor, Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{FileExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};
use std::time::{Duration, Instant, SystemTime};

mod archive;
mod auto_capture;
mod base_capture;
mod compose;
pub(crate) mod managed_close;
#[allow(dead_code)]
#[path = "../../metadata/src/metadata.rs"]
pub(crate) mod metadata;
mod recipe;
pub(crate) mod verity;
#[cfg(test)]
mod tests;
use archive::Archive;
pub use archive::DecodeStats;
const MAGIC: &[u8; 8] = b"ANTUPP01";
const RECIPE_MAGIC: &[u8; 8] = b"ANTUPP02";
const PEER_MAGIC: &[u8; 8] = b"ANTUPP03";
const METADATA_MAGIC: &[u8; 8] = b"ANTUPP04";
const PEER_METADATA_MAGIC: &[u8; 8] = b"ANTUPP05";
const PEER_BIT: usize = 1 << 31;
const SIDE_MAX: usize = 32 << 20;
const RECIPE_SIDE_MAX: usize = 128 << 20;
const MAX_RECIPE_PIECES: usize = 1 << 20;

#[derive(Deserialize)]
struct Expected {
    path: String,
    before: String,
    after: String,
    bytes: usize,
    after_bytes: Option<usize>,
}
impl Expected {
    fn final_size(&self) -> usize {
        self.after_bytes.unwrap_or(self.bytes)
    }
}
struct Span {
    offset: usize,
    bytes: Vec<u8>,
}
struct Entry {
    item: usize,
    after: [u8; 32],
    bytes: usize,
    patch: Patch,
    metadata: Option<ArtifactMetadata>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ArtifactMetadata {
    pub mode: u16,
    pub uid: u32,
    pub gid: u32,
    mtime_ns: u64,
}

impl ArtifactMetadata {
    fn capture(meta: &fs::Metadata) -> Result<Self> {
        let seconds = u64::try_from(meta.mtime()).context("mtime before Unix epoch")?;
        let nanos = u64::try_from(meta.mtime_nsec())?;
        ensure!(nanos < 1_000_000_000, "invalid mtime nanosecond field");
        let mtime_ns = seconds
            .checked_mul(1_000_000_000)
            .and_then(|value| value.checked_add(nanos))
            .context("mtime outside supported interval")?;
        let value = Self {
            mode: (meta.mode() & 0o7777) as u16,
            uid: meta.uid(),
            gid: meta.gid(),
            mtime_ns,
        };
        value.validate()?;
        Ok(value)
    }

    fn validate(self) -> Result<()> {
        ensure!(
            self.mode & !0o777 == 0 && self.mode & 0o400 != 0,
            "unsupported artifact permission bits"
        );
        ensure!(
            self.uid == unsafe { libc::geteuid() } && self.gid == unsafe { libc::getegid() },
            "artifact ownership does not match effective account"
        );
        ensure!(
            self.mtime_ns <= i64::MAX as u64,
            "mtime outside supported interval"
        );
        Ok(())
    }

    pub fn mtime(self) -> SystemTime {
        SystemTime::UNIX_EPOCH + Duration::from_nanos(self.mtime_ns)
    }

    fn encode(self, out: &mut Vec<u8>) {
        out.extend_from_slice(&self.mode.to_le_bytes());
        out.extend_from_slice(&self.uid.to_le_bytes());
        out.extend_from_slice(&self.gid.to_le_bytes());
        out.extend_from_slice(&self.mtime_ns.to_le_bytes());
    }

    fn decode(c: &mut Cursor<&[u8]>) -> Result<Self> {
        let value = Self {
            mode: u16::from_le_bytes(fixed(c)?),
            uid: u32::from_le_bytes(fixed(c)?),
            gid: u32::from_le_bytes(fixed(c)?),
            mtime_ns: u64::from_le_bytes(fixed(c)?),
        };
        value.validate()?;
        Ok(value)
    }
}

enum Patch {
    Fixed(Vec<Span>),
    Recipe(Vec<recipe::Piece>),
    Peer(usize),
}
impl Entry {
    fn boundaries(&self) -> Box<dyn Iterator<Item = usize> + '_> {
        match &self.patch {
            Patch::Fixed(spans) => Box::new(spans.iter().map(|span| span.offset)),
            Patch::Recipe(pieces) => Box::new(pieces.iter().map(|piece| piece.start)),
            Patch::Peer(_) => Box::new(std::iter::once(0)),
        }
    }
}

fn hash(data: &[u8]) -> [u8; 32] {
    Sha256::digest(data).into()
}
pub(crate) fn hex(digest: [u8; 32]) -> String {
    digest.iter().map(|b| format!("{b:02x}")).collect()
}
fn digest_file(path: &Path) -> Result<[u8; 32]> {
    let mut file = source(path)?;
    digest_reader(&mut file)
}
fn digest_reader(file: &mut File) -> Result<[u8; 32]> {
    let mut hasher = Sha256::new();
    io::copy(file, &mut hasher)?;
    Ok(hasher.finalize().into())
}
fn bound_archive(path: &Path) -> Result<([u8; 32], Archive)> {
    let (digest, archive, _) = bound_archive_with_identity(path)?;
    Ok((digest, archive))
}

fn bound_archive_with_identity(
    path: &Path,
) -> Result<([u8; 32], Archive, managed_close::FileIdentity)> {
    let (digest, archive, identity, _) = full_archive_from_file(source(path)?, false)?;
    Ok((digest, archive, identity))
}

// The verity measurement must already exist before we stream the digest. A
// proof can only be written if the very descriptor read by SHA-256 was sealed.
fn full_archive_from_file(
    mut file: File,
    capture_verity: bool,
) -> Result<([u8; 32], Archive, managed_close::FileIdentity, Option<verity::Proof>)> {
    let meta = file.metadata()?;
    ensure!(meta.is_file(), "base must be a regular file");
    let original = managed_close::FileIdentity::from(&meta);
    let verity_sha256 = capture_verity.then(|| verity::measure(&file)).flatten();
    let digest = digest_reader(&mut file)?;
    ensure!(
        managed_close::FileIdentity::from(&file.metadata()?) == original,
        "base changed while hashing"
    );
    let proof = verity_sha256.map(|verity_sha256| verity::Proof {
        byte_sha256: digest,
        verity_sha256,
        identity: original.clone(),
    });
    Ok((digest, Archive::open(file)?, original, proof))
}

pub fn source(path: &Path) -> Result<File> {
    Ok(OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NOATIME | libc::O_NONBLOCK)
        .open(path)?)
}
fn upper_path(root: &Path, path: &str) -> Result<PathBuf> {
    ensure!(
        Path::new(path)
            .components()
            .all(|c| matches!(c, Component::Normal(_))),
        "unsafe path"
    );
    let (tree, tail) = path
        .split_once("/target/")
        .context("expected archive target path")?;
    let ordinal = tree
        .strip_prefix("tree-")
        .context("expected worktree ordinal")?;
    ensure!(ordinal.len() == 2 && ordinal.bytes().all(|b| b.is_ascii_digit()));
    ensure!(!tail.is_empty(), "empty artifact path");
    let relative = Path::new(tail);
    ensure!(relative
        .components()
        .all(|c| matches!(c, Component::Normal(_))));
    Ok(root.join(format!("upper-{ordinal}")).join(relative))
}
fn exact_upper_paths(root: &Path, expected: &[Expected]) -> Result<()> {
    let mut pending = Vec::new();
    for entry in fs::read_dir(root)? {
        let entry = entry?;
        if entry.file_name().to_string_lossy().starts_with("upper-") {
            ensure!(
                entry.file_type()?.is_dir(),
                "upper root must be a directory"
            );
            pending.push(entry.path());
        }
    }
    let mut expected_names = expected
        .iter()
        .map(|r| upper_path(root, &r.path))
        .collect::<Result<Vec<_>>>()?;
    expected_names.sort();
    let mut names = Vec::new();
    while let Some(path) = pending.pop() {
        let meta = path.symlink_metadata()?;
        if meta.is_dir() {
            let upper_root = path.parent() == Some(root);
            check_xattrs(&source(&path)?, true, upper_root)
                .with_context(|| format!("checking upper directory {}", path.display()))?;
            ensure!(
                upper_root
                    || expected_names
                        .iter()
                        .any(|expected| expected.starts_with(&path)),
                "unexpected upper directory"
            );
            for item in fs::read_dir(path)? {
                pending.push(item?.path());
            }
        } else {
            ensure!(meta.is_file(), "unsupported upper object");
            names.push(path);
        }
    }
    names.sort();
    ensure!(
        names == expected_names,
        "unexpected upper files or missing changes"
    );
    Ok(())
}
fn check_upper_file(file: &File, metadata: &fs::Metadata, capture_metadata: bool) -> Result<()> {
    ensure!(
        (capture_metadata || metadata.mode() & 0o7777 == 0o644)
            && metadata.nlink() == 1
            && metadata.uid() == unsafe { libc::geteuid() }
            && metadata.gid() == unsafe { libc::getegid() },
        "unsupported upper file mode, link count, or ownership"
    );
    check_xattrs(file, false, false)
}

fn check_xattrs(file: &File, directory: bool, upper_root: bool) -> Result<()> {
    let fd = file.as_raw_fd();
    let size = unsafe { libc::flistxattr(fd, std::ptr::null_mut(), 0) };
    if size < 0 {
        return Err(io::Error::last_os_error()).context("listing upper extended attributes");
    }
    if size == 0 {
        return Ok(());
    }
    if size > 64 << 10 {
        return Err(auto_capture::unsupported(
            "upper extended attribute list exceeds size cap",
        ));
    }
    let mut names = vec![0_u8; size as usize];
    let read = unsafe { libc::flistxattr(fd, names.as_mut_ptr().cast(), names.len()) };
    ensure!(read == size, "upper extended attribute list changed");

    // The userxattr OverlayFS copy-up bookkeeping here describes inode identity.
    // File content is authenticated against the archive and manifest separately.
    for name in names.split_inclusive(|&byte| byte == 0) {
        let label = std::ffi::CStr::from_bytes_with_nul(name)?;
        let (expected_size, marker) = match label.to_bytes() {
            b"user.overlay.origin" => (0, None),
            b"user.overlay.impure" if directory => (1, Some(b'y')),
            b"user.overlay.uuid" if upper_root => (16, None),
            _ => {
                return Err(auto_capture::unsupported(format!(
                    "unsupported upper extended attributes: {label:?}"
                )))
            }
        };
        let mut value = [0_u8; 16];
        let len =
            unsafe { libc::fgetxattr(fd, label.as_ptr(), value.as_mut_ptr().cast(), value.len()) };
        if len < 0 {
            let error = io::Error::last_os_error();
            if error.raw_os_error() != Some(libc::ERANGE) {
                return Err(error).context("reading upper extended attribute");
            }
        }
        if len != expected_size || marker.is_some_and(|byte| byte != value[0]) {
            return Err(auto_capture::unsupported(format!(
                "unsupported upper extended attributes: {label:?}"
            )));
        }
    }
    Ok(())
}

fn spans<'a>(before: &'a [u8], after: &'a [u8]) -> impl Iterator<Item = (usize, &'a [u8])> {
    let mut offset = 0;
    std::iter::from_fn(move || {
        let start = offset
            + before[offset..]
                .iter()
                .zip(&after[offset..])
                .position(|(a, b)| a != b)?;
        let len = before[start..]
            .iter()
            .zip(&after[start..])
            .position(|(a, b)| a == b)
            .unwrap_or(after.len() - start);
        offset = start + len;
        Some((start, &after[start..offset]))
    })
}
fn number32(out: &mut Vec<u8>, value: usize) -> Result<()> {
    out.extend_from_slice(&u32::try_from(value)?.to_le_bytes());
    Ok(())
}
fn put(out: &Path, bytes: &[u8]) -> Result<()> {
    put_checked(out, bytes, || Ok(()))
}

fn put_checked(out: &Path, bytes: &[u8], ready: impl FnOnce() -> Result<()>) -> Result<()> {
    put_with_mode(out, bytes, 0o600, None, ready)
}
fn put_artifact(out: &Path, bytes: &[u8], meta: Option<ArtifactMetadata>) -> Result<()> {
    put_with_mode(
        out,
        bytes,
        meta.map_or(0o644, |value| u32::from(value.mode)),
        meta,
        || Ok(()),
    )
}
fn put_with_mode(
    out: &Path,
    bytes: &[u8],
    mode: u32,
    meta: Option<ArtifactMetadata>,
    ready: impl FnOnce() -> Result<()>,
) -> Result<()> {
    let folder = out
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut temp = tempfile::NamedTempFile::new_in(folder)?;
    temp.write_all(bytes)?;
    temp.as_file()
        .set_permissions(fs::Permissions::from_mode(mode))?;
    if let Some(meta) = meta {
        let actual = temp.as_file().metadata()?;
        ensure!(
            actual.uid() == meta.uid && actual.gid() == meta.gid,
            "restore destination selected different ownership"
        );
        check_xattrs(temp.as_file(), false, false)?;
        temp.as_file()
            .set_times(fs::FileTimes::new().set_modified(meta.mtime()))?;
        ensure!(
            ArtifactMetadata::capture(&temp.as_file().metadata()?)? == meta,
            "restore destination changed artifact metadata"
        );
    }
    temp.as_file().sync_all()?;
    ready()?;
    temp.persist_noclobber(out)?;
    File::open(folder)?.sync_all()?;
    Ok(())
}
fn number64(out: &mut Vec<u8>, value: usize) {
    out.extend_from_slice(&(value as u64).to_le_bytes());
}
fn fixed<const N: usize>(cursor: &mut Cursor<&[u8]>) -> Result<[u8; N]> {
    let mut bytes = [0; N];
    cursor.read_exact(&mut bytes)?;
    Ok(bytes)
}
fn get32(cursor: &mut Cursor<&[u8]>) -> Result<usize> {
    Ok(u32::from_le_bytes(fixed(cursor)?) as usize)
}
fn get64(cursor: &mut Cursor<&[u8]>) -> Result<usize> {
    Ok(usize::try_from(u64::from_le_bytes(fixed(cursor)?))?)
}
fn input(expected: &Path) -> Result<Vec<Expected>> {
    Ok(serde_json::from_reader(source(expected)?)?)
}
#[derive(Clone, Copy, PartialEq, Eq)]
enum PackMode {
    Automatic,
    Recipes,
    Metadata,
    MetadataWithPeers,
}

struct PackEntry {
    path: String,
    before: String,
    after: Option<String>,
    bytes: usize,
    final_size: usize,
}

impl From<Expected> for PackEntry {
    fn from(change: Expected) -> Self {
        let final_size = change.final_size();
        Self {
            path: change.path,
            before: change.before,
            after: Some(change.after),
            bytes: change.bytes,
            final_size,
        }
    }
}

fn pack(base: &Path, upper: &Path, expected: &Path, output: &Path, mode: PackMode) -> Result<()> {
    let start = Instant::now();
    let (archive_digest, mut archive) = bound_archive(base)?;
    let expected = input(expected)?;
    exact_upper_paths(upper, &expected)?;
    let changes: Vec<_> = expected.into_iter().map(PackEntry::from).collect();
    let stats = pack_entries(
        archive_digest,
        &mut archive,
        &changes,
        output,
        mode,
        start,
        |change| source(&upper_path(upper, &change.path)?),
        || Ok(()),
    )?;
    println!("{stats}");
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn pack_entries(
    archive_digest: [u8; 32],
    archive: &mut Archive,
    expected: &[PackEntry],
    output: &Path,
    mode: PackMode,
    start: Instant,
    open_upper: impl Fn(&PackEntry) -> Result<File>,
    validate_before_publish: impl FnOnce() -> Result<()>,
) -> Result<serde_json::Value> {
    let capture_metadata = matches!(mode, PackMode::Metadata | PackMode::MetadataWithPeers);
    let names: BTreeMap<_, _> = archive
        .index
        .items
        .iter()
        .enumerate()
        .map(|(id, item)| (item.path.clone(), id))
        .collect();
    let mut items = BTreeMap::new();
    for change in expected {
        let id = *names
            .get(&change.path)
            .context("expected artifact absent from base")?;
        ensure!(
            items.insert(id, change).is_none(),
            "duplicate requested artifact"
        );
    }
    let mut donors = BTreeMap::new();
    if matches!(mode, PackMode::Automatic | PackMode::MetadataWithPeers) {
        for (id, item) in archive.index.items.iter().enumerate() {
            donors
                .entry((item.bytes, item.sha256.clone()))
                .or_insert(id);
        }
    }
    let recipe_format = mode != PackMode::Automatic
        || items.iter().any(|(&id, change)| {
            change.final_size != change.bytes
                || change
                    .after
                    .as_ref()
                    .is_some_and(|after| donor_for(&donors, id, change.final_size, after).is_some())
        });
    let mut out = if capture_metadata {
        METADATA_MAGIC.to_vec()
    } else if recipe_format {
        RECIPE_MAGIC.to_vec()
    } else {
        MAGIC.to_vec()
    };
    let mut recipe_pieces = 0;
    let mut peer_files = 0;
    let mut peer_bytes = 0;
    let mut metadata_only_files = 0;
    out.extend_from_slice(&archive_digest);
    number32(&mut out, items.len())?;
    let mut changed_bytes = 0;
    let mut span_count = 0;
    let mut compared = 0;
    for (id, change) in items {
        let item = &archive.index.items[id];
        ensure!(
            item.bytes == change.bytes && item.sha256 == change.before,
            "expected base metadata mismatch"
        );
        let orig = archive.read_at(id, 0, change.bytes)?;
        ensure!(hex(hash(&orig)) == change.before, "base checksum failure");
        let mut file = open_upper(change)?;
        let meta = file.metadata()?;
        let final_size = change.final_size;
        ensure!(
            meta.is_file() && final_size <= archive::MAX_FILE && meta.len() == final_size as u64,
            "unexpected edited file size"
        );
        check_upper_file(&file, &meta, capture_metadata)
            .with_context(|| format!("checking upper file {}", change.path))?;
        let mut mutated = Vec::with_capacity(final_size);
        (&mut file)
            .take(final_size as u64 + 1)
            .read_to_end(&mut mutated)?;
        let metadata = if capture_metadata {
            let artifact = ArtifactMetadata::capture(&meta)?;
            let later = file.metadata()?;
            ensure!(
                ArtifactMetadata::capture(&later)? == artifact
                    && later.len() == meta.len()
                    && later.ctime() == meta.ctime()
                    && later.ctime_nsec() == meta.ctime_nsec(),
                "artifact metadata changed during capture"
            );
            check_upper_file(&file, &later, true)?;
            Some(artifact)
        } else {
            None
        };
        let after = hash(&mutated);
        let after_hex = hex(after);
        ensure!(
            mutated.len() == final_size
                && change.after.as_ref().is_none_or(|want| *want == after_hex),
            "unexpected edited content"
        );
        let same_content = orig == mutated;
        ensure!(
            !same_content || capture_metadata,
            "expected actual mutation"
        );
        let mut peer = None;
        if same_content {
            metadata_only_files += 1;
        } else if let Some(donor) = donor_for(&donors, id, final_size, &after_hex) {
            if matches_peer(archive, donor, &mutated)? {
                peer = Some(donor);
            }
        }
        number32(&mut out, if peer.is_some() { id | PEER_BIT } else { id })?;
        number64(&mut out, change.bytes);
        if recipe_format {
            number64(&mut out, final_size);
        }
        out.extend_from_slice(&after);
        if let Some(value) = metadata {
            value.encode(&mut out);
        }
        if let Some(donor) = peer {
            number32(&mut out, donor)?;
            ensure!(
                out.len() <= RECIPE_SIDE_MAX - 32,
                "checkpoint exceeds size cap"
            );
            peer_files += 1;
            peer_bytes += final_size;
        } else if same_content {
            recipe_pieces += recipe::write_identity(
                &mut out,
                final_size,
                RECIPE_SIDE_MAX - 32,
                MAX_RECIPE_PIECES - recipe_pieces,
            )?;
        } else if recipe_format {
            let (pieces, literals) = recipe::write(
                &mut out,
                &orig,
                &mutated,
                RECIPE_SIDE_MAX - 32,
                MAX_RECIPE_PIECES - recipe_pieces,
            )?;
            recipe_pieces += pieces;
            changed_bytes += literals;
        } else {
            let count_offset = out.len();
            number32(&mut out, 0)?;
            let mut count = 0;
            for (offset, bytes) in spans(&orig, &mutated) {
                number64(&mut out, offset);
                number32(&mut out, bytes.len())?;
                ensure!(
                    bytes.len() <= (SIDE_MAX - 32).saturating_sub(out.len()),
                    "checkpoint exceeds size cap"
                );
                out.extend_from_slice(bytes);
                changed_bytes += bytes.len();
                count += 1;
            }
            out[count_offset..count_offset + 4]
                .copy_from_slice(&u32::try_from(count)?.to_le_bytes());
            span_count += count;
        }
        compared += mutated.len();
    }
    let sidecar_version = match (capture_metadata, peer_files > 0, recipe_format) {
        (true, true, _) => {
            out[..PEER_METADATA_MAGIC.len()].copy_from_slice(PEER_METADATA_MAGIC);
            5
        }
        (true, false, _) => 4,
        (false, true, _) => {
            out[..PEER_MAGIC.len()].copy_from_slice(PEER_MAGIC);
            3
        }
        (false, false, true) => 2,
        (false, false, false) => 1,
    };
    out.extend_from_slice(&hash(&out));
    put_checked(output, &out, validate_before_publish)?;
    Ok(
        json!({"files":expected.len(),"compared_logical_bytes":compared,"stored_changed_bytes":changed_bytes,
         "spans":span_count,"recipe_pieces":recipe_pieces,"peer_files":peer_files,"peer_logical_bytes":peer_bytes,
         "metadata_only_files":metadata_only_files,
         "sidecar_version":sidecar_version,"metadata":if capture_metadata { "mode-uid-gid-mtime-empty-xattrs" } else { "content-only" },"sidecar_logical_bytes":out.len(),"base_sha256":hex(archive_digest),"pack_s":start.elapsed().as_secs_f64()}),
    )
}
fn donor_for(
    donors: &BTreeMap<(usize, String), usize>,
    id: usize,
    final_size: usize,
    after: &str,
) -> Option<usize> {
    donors
        .get(&(final_size, after.to_owned()))
        .copied()
        .filter(|&donor| donor != id)
}

fn matches_peer(archive: &mut Archive, donor: usize, expected: &[u8]) -> Result<bool> {
    const CHECK_BLOCK: usize = 1 << 20;
    for (index, bytes) in expected.chunks(CHECK_BLOCK).enumerate() {
        if archive.read_at(donor, index * CHECK_BLOCK, bytes.len())? != bytes {
            return Ok(false);
        }
    }
    Ok(true)
}

fn load(sidecar: &Path, expected_base: [u8; 32], archive: &Archive) -> Result<Vec<Entry>> {
    read_records(sidecar, expected_base, archive, |entry, _| Ok(entry))
}

// The mount keeps decoded entries. Composition copies the validated wire records so
// that neither file payloads nor compressed recipes need to be decoded a second time.
fn read_records<T>(
    sidecar: &Path,
    expected_base: [u8; 32],
    archive: &Archive,
    mut record: impl FnMut(Entry, &[u8]) -> Result<T>,
) -> Result<Vec<T>> {
    let mut file = source(sidecar)?;
    let mut version = [0; 8];
    file.read_exact(&mut version)?;
    let (recipe_format, size_limit) = match &version {
        MAGIC => (false, SIDE_MAX),
        RECIPE_MAGIC | PEER_MAGIC | METADATA_MAGIC | PEER_METADATA_MAGIC => (true, RECIPE_SIDE_MAX),
        _ => bail!("sidecar version"),
    };
    let mut bytes = version.to_vec();
    file.take((size_limit - version.len()) as u64 + 1)
        .read_to_end(&mut bytes)?;
    ensure!((76..=size_limit).contains(&bytes.len()), "sidecar size");
    let (data, checksum) = bytes.split_at(bytes.len() - 32);
    ensure!(hash(data) == checksum, "sidecar checksum");
    let mut c = Cursor::new(data);
    c.set_position(8);
    ensure!(fixed::<32>(&mut c)? == expected_base, "wrong base digest");
    let count = get32(&mut c)?;
    ensure!(count <= archive.index.items.len(), "invalid entry count");
    let mut entries = Vec::new();
    let mut previous = None;
    let mut references = MAX_RECIPE_PIECES;
    let mut any_peer = false;
    for _ in 0..count {
        let start = c.position() as usize;
        let tagged_item = get32(&mut c)?;
        let peer =
            matches!(&version, PEER_MAGIC | PEER_METADATA_MAGIC) && tagged_item & PEER_BIT != 0;
        any_peer |= peer;
        let item = if peer {
            tagged_item & !PEER_BIT
        } else {
            tagged_item
        };
        ensure!(
            previous.is_none_or(|old| old < item),
            "entries not distinct and sorted"
        );
        let info = archive.index.items.get(item).context("unknown item id")?;
        ensure!(get64(&mut c)? == info.bytes, "wrong item size");
        let bytes = if recipe_format {
            get64(&mut c)?
        } else {
            info.bytes
        };
        ensure!(bytes <= archive::MAX_FILE, "output exceeds file size limit");
        let after = fixed(&mut c)?;
        let metadata = if matches!(&version, METADATA_MAGIC | PEER_METADATA_MAGIC) {
            Some(ArtifactMetadata::decode(&mut c)?)
        } else {
            None
        };
        let patch = if peer {
            let donor = get32(&mut c)?;
            let donor_info = archive
                .index
                .items
                .get(donor)
                .context("unknown peer item id")?;
            ensure!(
                donor != item && donor_info.bytes == bytes && donor_info.sha256 == hex(after),
                "peer metadata mismatch"
            );
            Patch::Peer(donor)
        } else if recipe_format {
            Patch::Recipe(recipe::read(&mut c, info.bytes, bytes, &mut references)?)
        } else {
            Patch::Fixed(load_spans(&mut c, info.bytes)?)
        };
        previous = Some(item);
        let entry = Entry {
            item,
            after,
            bytes,
            patch,
            metadata,
        };
        entries.push(record(entry, &data[start..c.position() as usize])?);
    }
    ensure!(
        &version != PEER_METADATA_MAGIC || any_peer,
        "metadata peer format has no peer entries"
    );
    ensure!(c.position() as usize == data.len(), "trailing sidecar data");
    Ok(entries)
}
fn load_spans(c: &mut Cursor<&[u8]>, bytes: usize) -> Result<Vec<Span>> {
    let num = get32(c)?;
    let size = c.get_ref().len();
    ensure!(
        num > 0 && num <= (size - c.position() as usize) / 13,
        "invalid span count"
    );
    let mut spans = Vec::new();
    let mut end = 0;
    for _ in 0..num {
        let offset = get64(c)?;
        let len = get32(c)?;
        ensure!(
            offset >= end && offset <= bytes && len > 0 && len <= bytes - offset,
            "invalid span bounds"
        );
        ensure!(len <= size - c.position() as usize, "truncated span");
        let mut bytes = vec![0; len];
        c.read_exact(&mut bytes)?;
        spans.push(Span { offset, bytes });
        end = offset + len;
    }
    Ok(spans)
}
fn projected(
    archive: &mut Archive,
    id: usize,
    offset: usize,
    len: usize,
    entry: Option<&Entry>,
) -> Result<Vec<u8>> {
    let Some(change) = entry else {
        return archive.read_at(id, offset, len);
    };
    ensure!(
        offset <= change.bytes && len <= change.bytes - offset,
        "invalid read range"
    );
    if len == 0 {
        return Ok(Vec::new());
    }
    match &change.patch {
        Patch::Peer(donor) => archive.read_at(*donor, offset, len),
        Patch::Recipe(pieces) => recipe::read_range(pieces, offset, len, |from, count| {
            archive.read_at(id, from, count)
        }),
        Patch::Fixed(spans) => {
            let mut bytes = archive.read_at(id, offset, len)?;
            let first = spans.partition_point(|span| span.offset + span.bytes.len() <= offset);
            for run in &spans[first..] {
                if run.offset >= offset + len {
                    break;
                }
                let start = run.offset.max(offset);
                let end = (run.offset + run.bytes.len()).min(offset + len);
                bytes[start - offset..end - offset]
                    .copy_from_slice(&run.bytes[start - run.offset..end - run.offset]);
            }
            Ok(bytes)
        }
    }
}
pub struct ReadView {
    archive: Archive,
    entries: Vec<Entry>,
    pub base_digest: [u8; 32],
}

impl ReadView {
    pub fn open(base: &Path, sidecar: &Path) -> Result<Self> {
        let (digest, archive) = bound_archive(base)?;
        Self::from_archive(digest, archive, sidecar)
    }

    pub(crate) fn open_with_verity(
        base: &Path,
        sidecar: &Path,
        expected_sha256: &str,
        proof: Option<&verity::Proof>,
    ) -> Result<(Self, bool)> {
        let file = source(base)?;
        let info = file.metadata()?;
        ensure!(info.is_file(), "base must be a regular file");
        if let Some(proof) = proof {
            if hex(proof.byte_sha256) == expected_sha256
                && managed_close::FileIdentity::from(&info) == proof.identity
                && verity::measure(&file) == Some(proof.verity_sha256)
            {
                let view = Self::from_archive(proof.byte_sha256, Archive::open(file)?, sidecar)?;
                return Ok((view, true));
            }
        }
        // Always fall back on the same descriptor. No path lookup can switch the
        // archive after the measurement or between the hash and Archive::open.
        let (digest, archive, _, _) = full_archive_from_file(file, false)?;
        Ok((Self::from_archive(digest, archive, sidecar)?, false))
    }

    fn from_archive(digest: [u8; 32], archive: Archive, sidecar: &Path) -> Result<Self> {
        let entries = load(sidecar, digest, &archive)?;
        Ok(Self {
            archive,
            entries,
            base_digest: digest,
        })
    }

    pub fn configure_block_cache(
        &mut self,
        enabled: bool,
        collect: bool,
    ) -> Option<std::sync::Arc<DecodeStats>> {
        self.archive.configure_cache(enabled, collect)
    }

    pub fn require_edit_metadata(&self) -> Result<()> {
        ensure!(
            self.entries.iter().all(|entry| entry.metadata.is_some()),
            "base metadata requires captured metadata for every checkpoint edit"
        );
        Ok(())
    }

    pub fn entries(&self) -> impl Iterator<Item = (&str, usize)> {
        self.archive
            .index
            .items
            .iter()
            .enumerate()
            .map(|(id, item)| {
                (
                    item.path.as_str(),
                    self.entry(id).map_or(item.bytes, |entry| entry.bytes),
                )
            })
    }

    pub fn metadata(&self, id: usize) -> Option<ArtifactMetadata> {
        self.entry(id).and_then(|entry| entry.metadata)
    }

    fn entry(&self, id: usize) -> Option<&Entry> {
        find_entry(&self.entries, id)
    }
    pub fn read(&mut self, id: usize, offset: usize, len: usize) -> Result<Vec<u8>> {
        projected(
            &mut self.archive,
            id,
            offset,
            len,
            find_entry(&self.entries, id),
        )
    }
}

fn find_entry(entries: &[Entry], id: usize) -> Option<&Entry> {
    entries
        .binary_search_by_key(&id, |entry| entry.item)
        .ok()
        .map(|index| &entries[index])
}

fn verified(
    base: &Path,
    side: &Path,
    upper: &Path,
    expected: &Path,
    restored: &Path,
) -> Result<()> {
    let start = Instant::now();
    let (sha, mut archive) = bound_archive(base)?;
    let changes = load(side, sha, &archive)?;
    let expected = input(expected)?;
    exact_upper_paths(upper, &expected)?;
    let by_path: BTreeMap<_, _> = expected.iter().map(|e| (e.path.as_str(), e)).collect();
    ensure!(by_path.len() == changes.len() && by_path.len() == expected.len());
    let map: BTreeMap<_, _> = changes.iter().map(|v| (v.item, v)).collect();
    fs::create_dir(restored)?;
    let mut all_files = 0;
    let mut restored_bytes = 0;
    let mut boundary_reads = 0;
    for id in 0..archive.index.items.len() {
        let item = &archive.index.items[id];
        let changed = map.get(&id).copied();
        let path = item.path.clone();
        let base_size = item.bytes;
        let bytes = changed.map_or(base_size, |entry| entry.bytes);
        let expected_unchanged = item.sha256.clone();
        let output = projected(&mut archive, id, 0, bytes, changed)?;
        if let Some(change) = changed {
            let e = by_path
                .get(path.as_str())
                .context("unexpected changed item")?;
            ensure!(
                e.before == expected_unchanged && e.bytes == base_size && e.final_size() == bytes
            );
            let f = source(&upper_path(upper, &path)?)?;
            ensure!(
                hash(&output) == change.after && hex(change.after) == e.after,
                "edited checksum mismatch"
            );
            ensure!(
                f.metadata()?.len() == bytes as u64
                    && digest_file(&upper_path(upper, &path)?)? == change.after,
                "upper checksum mismatch"
            );
            let target = restored.join(&path);
            fs::create_dir_all(target.parent().unwrap())?;
            if let Some(meta) = change.metadata {
                let native = f.metadata()?;
                check_upper_file(&f, &native, true)?;
                ensure!(
                    ArtifactMetadata::capture(&native)? == meta,
                    "upper metadata mismatch"
                );
            }
            put_artifact(&target, &output, change.metadata)?;
            restored_bytes += bytes;
            for boundary in change.boundaries().chain(std::iter::once(bytes)) {
                let offset = boundary.saturating_sub(17);
                let len = (bytes - offset).min(4096);
                let actual = projected(&mut archive, id, offset, len, changed)?;
                let mut ordinary = vec![0; len];
                f.read_exact_at(&mut ordinary, offset as u64)?;
                ensure!(actual == ordinary, "changed-range proof failed");
                boundary_reads += 1;
            }
        } else {
            ensure!(
                hex(hash(&output)) == expected_unchanged,
                "clean content checksum mismatch"
            );
        }
        all_files += 1;
    }
    let mut state = 0x7819_u64;
    let mut random = || {
        state = state
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        state as usize
    };
    let random_reads = if changes.is_empty() { 0 } else { 1024 };
    for _ in 0..random_reads {
        let entry = &changes[random() % changes.len()];
        let item = &archive.index.items[entry.item];
        let bytes = entry.bytes;
        let path = item.path.clone();
        let len = bytes.min(4096);
        let offset = random() % (bytes - len + 1);
        let actual = projected(&mut archive, entry.item, offset, len, Some(entry))?;
        let mut ordinary = vec![0; len];
        source(&upper_path(upper, &path)?)?.read_exact_at(&mut ordinary, offset as u64)?;
        ensure!(actual == ordinary, "random-range parity failed");
    }
    for change in &expected {
        ensure!(
            hex(digest_file(&restored.join(&change.path))?) == change.after,
            "materialized checksum failure"
        );
    }
    println!(
        "{}",
        json!({"files_verified":all_files,"edited_files_restored":expected.len(),
        "restored_logical_bytes":restored_bytes,"changed_boundary_reads":boundary_reads,
        "random_range_reads":random_reads,"verify_restore_s":start.elapsed().as_secs_f64()})
    );
    Ok(())
}
fn restore(base: &Path, sidecar: &Path, destination: &Path, all: bool) -> Result<()> {
    let start = Instant::now();
    let (sha, mut archive) = bound_archive(base)?;
    let entries = load(sidecar, sha, &archive)?;
    fs::create_dir(destination)?;
    let mut logical = 0;
    let mut files = 0;
    for id in 0..archive.index.items.len() {
        let change = find_entry(&entries, id);
        if !all && change.is_none() {
            continue;
        }
        let item = &archive.index.items[id];
        upper_path(Path::new("."), &item.path)?;
        let target = destination.join(&item.path);
        let len = change.map_or(item.bytes, |entry| entry.bytes);
        let expected = change.map_or_else(|| item.sha256.clone(), |entry| hex(entry.after));
        let data = projected(&mut archive, id, 0, len, change)?;
        ensure!(
            hex(hash(&data)) == expected,
            "reconstructed artifact checksum"
        );
        fs::create_dir_all(target.parent().unwrap())?;
        put_artifact(&target, &data, change.and_then(|entry| entry.metadata))?;
        logical += len;
        files += 1;
    }
    println!(
        "{}",
        json!({"files":files,"logical":logical,"restore_s":start.elapsed().as_secs_f64()})
    );
    Ok(())
}
fn verify_base(base: &Path) -> Result<()> {
    let start = Instant::now();
    let (digest, mut archive) = bound_archive(base)?;
    let mut logical = 0;
    for id in 0..archive.index.items.len() {
        let item = &archive.index.items[id];
        let size = item.bytes;
        let expected = item.sha256.clone();
        let data = archive.read_at(id, 0, size)?;
        ensure!(
            hex(hash(&data)) == expected,
            "base content checksum mismatch"
        );
        logical += size;
    }
    println!(
        "{}",
        json!({"archive_sha256":hex(digest),"files_verified":archive.index.items.len(),
        "logical_bytes":logical,"verify_s":start.elapsed().as_secs_f64()})
    );
    Ok(())
}
fn main() -> Result<()> {
    let a: Vec<_> = std::env::args().collect();
    match a.get(1).map(String::as_str) {
        Some("pack" | "pack-v2" | "pack-v4" | "pack-metadata") if a.len()==6 => {
            let mode = match a[1].as_str() {
                "pack-v2" => PackMode::Recipes,
                "pack-v4" => PackMode::Metadata,
                "pack-metadata" => PackMode::MetadataWithPeers,
                _ => PackMode::Automatic,
            };
            pack(a[2].as_ref(), a[3].as_ref(), a[4].as_ref(), a[5].as_ref(), mode)
        }
        Some("pack-auto") if a.len() == 5 || a.len() == 7 && a[5] == "--base-metadata" => {
            let metadata = a.get(6).map(Path::new);
            match auto_capture::run(Path::new(&a[2]), Path::new(&a[3]), Path::new(&a[4]), metadata) {
                Err(error) if auto_capture::is_unsupported(&error) => {
                    eprintln!("{error:#}");
                    std::process::exit(3);
                }
                result => result,
            }
        }
        Some("compose") if a.len() == 6 =>
            compose::compose(Path::new(&a[2]), Path::new(&a[3]), Path::new(&a[4]), Path::new(&a[5])),
        Some("close") if a.len() == 6 || a.len() == 8 && a[6] == "--base-metadata" =>
            managed_close::close(Path::new(&a[2]), Path::new(&a[3]), Path::new(&a[4]),
                                 Path::new(&a[5]), a.get(7).map(Path::new)),
        Some("close-next") if a.len() == 4 => managed_close::close_next(a[2].as_ref(), a[3].as_ref()),
        Some("fork") if a.len() == 4 => managed_close::fork(a[2].as_ref(), a[3].as_ref()),
        Some("advance") if a.len() == 3 => managed_close::advance(a[2].as_ref()),
        Some("verify-restore") if a.len()==7 => verified(a[2].as_ref(),a[3].as_ref(),a[4].as_ref(),a[5].as_ref(),a[6].as_ref()),
        Some("restore") if a.len()==5 => restore(a[2].as_ref(),a[3].as_ref(),a[4].as_ref(), false),
        Some("restore-all") if a.len()==5 => restore(a[2].as_ref(),a[3].as_ref(),a[4].as_ref(), true),
        Some("capture-base-metadata") if a.len()>=5 => base_capture::run(a[2].as_ref(), a[3].as_ref(), &a[4..]),
        Some("verify-base") if a.len()==3 => verify_base(a[2].as_ref()),
        _ => bail!("expected pack[-v2|-v4|-metadata] BASE LAYERS EXPECTED NEW_SIDECAR, pack-auto BASE LAYERS NEW_SIDECAR [--base-metadata FILE], compose BASE OLD NEW NEW_SIDECAR, close BASE CURRENT LAYERS NEW_GENERATION [--base-metadata FILE], close-next PREVIOUS_GENERATION NEW_GENERATION, advance STORE, fork GENERATION NEW_GENERATION, verify-restore BASE SIDECAR LAYERS EXPECTED NEW_STAGING, restore[-all] BASE SIDECAR NEW_STAGING, verify-base BASE, or capture-base-metadata BASE NEW_METADATA TREE [TREE ...]"),
    }
}
