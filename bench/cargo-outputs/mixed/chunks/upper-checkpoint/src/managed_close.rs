use super::{auto_capture, bound_archive, check_xattrs, compose, put, read_records, source};
use anyhow::{ensure, Context, Result};
use rustix::fs::{flock, renameat_with, FlockOperation, RenameFlags};
use serde::Deserialize;
use serde_json::json;
use std::collections::HashSet;
use std::ffi::OsStr;
use std::fs::{self, DirBuilder, File, FileTimes, OpenOptions};
use std::io::Read;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{DirBuilderExt, FileExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};

fn original(path: &Path, directory: bool) -> Result<PathBuf> {
    let path: PathBuf = path.components().collect();
    let kind = path.symlink_metadata()?.file_type();
    ensure!(
        if directory {
            kind.is_dir()
        } else {
            kind.is_file()
        },
        "unexpected input type: {}",
        path.display()
    );
    Ok(path.canonicalize()?)
}

fn private_dir(path: &Path) -> Result<()> {
    Ok(DirBuilder::new().mode(0o700).create(path)?)
}

#[derive(Deserialize)]
pub(crate) struct Reopen {
    format: u32,
    outcome: String,
    pub(crate) archive: PathBuf,
    pub(crate) base_sha256: String,
    pub(crate) base_metadata: Option<PathBuf>,
    metadata_checksum: Option<String>,
    pub(crate) checkpoint: PathBuf,
    checkpoint_checksum: String,
    pub(crate) layers: PathBuf,
    layers_id: (u64, u64),
    #[serde(skip)]
    store_lease: Option<File>,
}

fn regular(path: &Path) -> Result<File> {
    let f = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW | libc::O_NOATIME)
        .open(path)?;
    ensure!(f.metadata()?.is_file(), "expected regular input file");
    Ok(f)
}

// Both formats end in a SHA-256 checksum which their original readers also
// verify. Pin that checksum so a different, valid checkpoint cannot be substituted.
fn trailer(path: &Path) -> Result<String> {
    let f = regular(path)?;
    let offset = f
        .metadata()?
        .len()
        .checked_sub(32)
        .context("truncated checksum")?;
    let mut bytes = [0; 32];
    f.read_exact_at(&mut bytes, offset)?;
    Ok(super::hex(bytes))
}

impl Reopen {
    pub(crate) fn load(current: &Path) -> Result<Self> {
        // Readers of STORE/current keep its shared lock for the mount's lifetime.
        // Select the receipt only after locking so a concurrent advance cannot
        // reopen a retired but still writable generation.
        let normalized: PathBuf = current.components().collect();
        let current = normalized.as_path();
        let (folder, store_lease) = if current.file_name() == Some(OsStr::new("current"))
            && current.symlink_metadata()?.is_symlink()
        {
            let store = current
                .parent()
                .filter(|p| !p.as_os_str().is_empty())
                .unwrap_or(Path::new("."));
            let store = original(store, true)?;
            let lease = store_lock(&store, FlockOperation::NonBlockingLockShared)?;
            (current_folder(&store)?, Some(lease))
        } else {
            (original(current, true)?, None)
        };
        let file = regular(&folder.join("reopen.json"))?;
        ensure!(file.metadata()?.len() <= 1 << 20, "invalid reopen receipt");
        let mut bytes = Vec::new();
        file.take((1 << 20) + 1).read_to_end(&mut bytes)?;
        let mut checksum = Vec::new();
        regular(&folder.join("reopen.sha256"))?
            .take(33)
            .read_to_end(&mut checksum)?;
        ensure!(
            checksum == super::hash(&bytes),
            "reopen receipt checksum mismatch"
        );
        let mut saved: Self = serde_json::from_slice(&bytes)?;
        saved.store_lease = store_lease;
        ensure!(
            saved.format == 1
                && matches!(
                    saved.outcome.as_str(),
                    "checkpointed" | "retained" | "unchanged"
                ),
            "unknown reopen format"
        );
        ensure!(
            saved.archive.is_absolute()
                && saved.checkpoint.is_absolute()
                && saved.layers.is_absolute()
                && saved.base_metadata.as_ref().is_none_or(|p| p.is_absolute()),
            "reopen paths must be absolute"
        );
        ensure!(
            trailer(&saved.checkpoint)? == saved.checkpoint_checksum,
            "reopen checkpoint changed"
        );
        ensure!(
            saved.base_metadata.as_deref().map(trailer).transpose()? == saved.metadata_checksum,
            "reopen base metadata changed"
        );
        Ok(saved)
    }

    fn lock(&self, operation: FlockOperation) -> Result<File> {
        let f = layer_lock(&self.layers, operation)?;
        let m = f.metadata()?;
        ensure!(
            (m.dev(), m.ino()) == self.layers_id,
            "reopen writable layers changed"
        );
        Ok(f)
    }

    #[allow(dead_code)] // Used by the separately compiled mount executable.
    pub(crate) fn lease(&self) -> Result<File> {
        // A generation includes writable OverlayFS directories. Multiple
        // worktrees use this one lower, but two mount owners must never attach
        // independent overlays to the same upper/work pair.
        self.lock(FlockOperation::NonBlockingLockExclusive)
    }
}

fn layer_lock(path: &Path, operation: FlockOperation) -> Result<File> {
    let f = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW)
        .open(path)?;
    flock(&f, operation).context("another session holds the layers directory lock")?;
    Ok(f)
}

pub(super) fn close_next(current: &Path, destination: &Path) -> Result<()> {
    let saved = Reopen::load(current)?;
    let _lock = saved.lock(FlockOperation::NonBlockingLockExclusive)?;
    let receipt = close_locked(
        &saved.archive,
        &saved.checkpoint,
        &saved.layers,
        destination,
        saved.base_metadata.as_deref(),
        Some(&saved.base_sha256),
        true,
    )?;
    println!("{receipt}");
    Ok(())
}

// Kernel mountinfo octal-escapes whitespace and backslashes. Compare the
// device and inode too, since a bind alias can have a different path.
fn mount_path(value: &[u8]) -> PathBuf {
    let mut plain = Vec::with_capacity(value.len());
    let mut i = 0;
    while i < value.len() {
        if value[i] == b'\\'
            && value.len() - i >= 4
            && (b'0'..=b'3').contains(&value[i + 1])
            && value[i + 2..i + 4]
                .iter()
                .all(|c| (b'0'..=b'7').contains(c))
        {
            plain.push(
                (value[i + 1] - b'0') * 64 + (value[i + 2] - b'0') * 8 + (value[i + 3] - b'0'),
            );
            i += 4;
        } else {
            plain.push(value[i]);
            i += 1;
        }
    }
    PathBuf::from(OsStr::from_bytes(&plain))
}

pub(super) fn check_detached(layers: &Path) -> Result<()> {
    let mut roots = HashSet::new();
    for entry in layers.read_dir()? {
        let entry = entry?;
        if entry.file_name().as_bytes().starts_with(b"upper-") {
            let m = entry.path().symlink_metadata()?;
            roots.insert((m.dev(), m.ino()));
        }
    }
    for line in fs::read("/proc/self/mountinfo")?.split(|b| *b == b'\n') {
        let Some(separator) = line.windows(3).position(|p| p == b" - ") else {
            continue;
        };
        let mut info = line[separator + 3..].split(|c| *c == b' ');
        if info.next() != Some(b"overlay") {
            continue;
        }
        let Some(options) = info.nth(1) else { continue };
        for path in options
            .split(|c| *c == b',')
            .filter_map(|o| o.strip_prefix(b"upperdir="))
        {
            let upper = mount_path(path);
            let ours = upper.starts_with(layers)
                || layers.starts_with(&upper)
                || fs::metadata(&upper).is_ok_and(|m| roots.contains(&(m.dev(), m.ino())));
            ensure!(!ours, "detach the active writable overlay before closing");
        }
    }
    Ok(())
}

// OverlayFS exposes the upper root's attributes at the merged root. An
// ordinary mkdir here would change its mtime, even with a perfect checkpoint.
fn fresh_layers(previous: &Path, destination: &Path) -> Result<()> {
    private_dir(destination)?;
    for entry in previous.read_dir()? {
        let entry = entry?;
        let name = entry.file_name();
        let Some(ordinal) = name.as_bytes().strip_prefix(b"upper-") else {
            continue;
        };
        ensure!(
            ordinal.len() == 2 && ordinal.iter().all(u8::is_ascii_digit),
            "unexpected layer name"
        );
        let src = source(&entry.path())?;
        let attr = src.metadata()?;
        let path = destination.join(&name);
        private_dir(&path)?;
        let dir = File::open(&path)?;
        dir.set_permissions(fs::Permissions::from_mode(attr.mode() & 0o777))?;
        dir.set_times(FileTimes::new().set_modified(attr.modified()?))?;
        let made = dir.metadata()?;
        ensure!(
            made.uid() == attr.uid()
                && made.gid() == attr.gid()
                && made.mode() == attr.mode()
                && made.modified()? == attr.modified()?,
            "new upper cannot represent original root attributes"
        );
        check_xattrs(&dir, true, true)?;
        dir.sync_all()?;
        let work = destination.join(format!("work-{}", std::str::from_utf8(ordinal)?));
        private_dir(&work)?;
        File::open(work)?.sync_all()?;
    }
    File::open(destination)?.sync_all()?;
    Ok(())
}

pub(super) fn close(
    base: &Path,
    previous: &Path,
    layers: &Path,
    destination: &Path,
    base_metadata: Option<&Path>,
) -> Result<()> {
    let base = original(base, false)?;
    let previous = original(previous, false)?;
    let layers = original(layers, true)?;
    let base_metadata = base_metadata.map(|p| original(p, false)).transpose()?;
    let _lock = layer_lock(&layers, FlockOperation::NonBlockingLockExclusive)?;
    let receipt = close_locked(
        &base,
        &previous,
        &layers,
        destination,
        base_metadata.as_deref(),
        None,
        true,
    )?;
    println!("{receipt}");
    Ok(())
}

fn close_locked(
    base: &Path,
    previous: &Path,
    layers: &Path,
    destination: &Path,
    base_metadata: Option<&Path>,
    expected_digest: Option<&str>,
    publish_if_unchanged: bool,
) -> Result<serde_json::Value> {
    let name = destination
        .file_name()
        .context("new generation needs a directory name")?;
    let parent = destination
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."))
        .canonicalize()?;
    let published = parent.join(name);
    ensure!(
        !parent.starts_with(layers),
        "new generation must be outside the existing writable layers"
    );
    match published.symlink_metadata() {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
        Ok(_) => anyhow::bail!("generation already exists: {}", published.display()),
        Err(e) => return Err(e.into()),
    }
    let stage = tempfile::Builder::new()
        .prefix(".anton-close-")
        .permissions(fs::Permissions::from_mode(0o700))
        .tempdir_in(&parent)?;
    let delta = stage.path().join("delta");
    let (digest, mut archive) = bound_archive(base)?;
    let base_sha256 = super::hex(digest);
    ensure!(
        expected_digest.is_none_or(|expected| expected == base_sha256),
        "reopen archive changed"
    );
    let capture = auto_capture::run_bound(digest, &mut archive, layers, &delta, base_metadata);
    let compacted = capture.and_then(|stats| {
        if stats["files"].as_u64() == Some(0) {
            return Ok(None);
        }
        compose::combine(
            digest,
            &archive,
            previous,
            &delta,
            &stage.path().join("checkpoint"),
        )?;
        fresh_layers(layers, &stage.path().join("layers"))?;
        Ok(Some(stats))
    });
    if delta.try_exists()? {
        fs::remove_file(&delta)?;
    }
    let (outcome, detail) = match compacted {
        Ok(Some(stats)) => ("checkpointed", stats),
        Ok(None) => ("unchanged", json!({"files": 0})),
        Err(e) if auto_capture::is_unsupported(&e) => {
            ("retained", json!({"reason": e.to_string()}))
        }
        Err(e) => return Err(e),
    };
    let (selected, writable) = if outcome == "checkpointed" {
        (published.join("checkpoint"), published.join("layers"))
    } else {
        // Returning a fresh upper, or an empty checkpoint, would resurrect
        // deletions or roll back edits from an earlier session.
        read_records(previous, digest, &archive, |entry, _| {
            ensure!(
                base_metadata.is_none() || entry.metadata.is_some(),
                "previous checkpoint lacks edit metadata"
            );
            Ok(())
        })?;
        (previous.to_owned(), layers.to_owned())
    };
    let (side_path, layers_path) = if outcome == "checkpointed" {
        (stage.path().join("checkpoint"), stage.path().join("layers"))
    } else {
        (selected.clone(), writable.clone())
    };
    let identity = layers_path.symlink_metadata()?;
    let receipt = json!({
        "format": 1, "outcome": outcome, "archive": base, "base_metadata": base_metadata,
        "base_sha256": base_sha256, "metadata_checksum": base_metadata.map(trailer).transpose()?,
        "checkpoint": selected, "checkpoint_checksum": trailer(&side_path)?,
        "layers": writable, "layers_id": [identity.dev(), identity.ino()], "capture": detail,
    });
    if outcome != "checkpointed" && !publish_if_unchanged {
        return Ok(receipt);
    }
    let encoded = serde_json::to_vec_pretty(&receipt)?;
    put(&stage.path().join("reopen.json"), &encoded)?;
    put(&stage.path().join("reopen.sha256"), &super::hash(&encoded))?;
    let parent_fd = File::open(&parent)?;
    renameat_with(
        &parent_fd,
        stage.path().file_name().unwrap(),
        &parent_fd,
        name,
        RenameFlags::NOREPLACE,
    )?;
    // After rename the old name belongs to nobody. Disarm TempDir so its
    // destructor cannot touch a new directory another closer puts there.
    let _ = stage.keep();
    parent_fd.sync_all()?;
    Ok(receipt)
}

fn store_lock(store: &Path, operation: FlockOperation) -> Result<File> {
    let fd = layer_lock(store, operation)?;
    let meta = fd.metadata()?;
    ensure!(
        meta.uid() == unsafe { libc::geteuid() } && meta.mode() & 0o077 == 0,
        "generation store must be owned and private"
    );
    Ok(fd)
}

fn current_folder(store: &Path) -> Result<PathBuf> {
    let target = fs::read_link(store.join("current"))?;
    // A store pointer always identifies a single child by name.
    ensure!(
        target
            .file_name()
            .is_some_and(|name| name == target.as_os_str()),
        "invalid generation pointer"
    );
    original(&store.join(target), true)
}

pub(super) fn advance(store: &Path) -> Result<()> {
    let store = original(store, true)?;
    let store_fd = store_lock(&store, FlockOperation::NonBlockingLockExclusive)?;
    let current = current_folder(&store)?;
    let saved = Reopen::load(&current)?;
    let _layers = saved.lock(FlockOperation::NonBlockingLockExclusive)?;

    // A terminated writer may leave one complete, unselected generation.
    // Skip existing names; neither a retry nor a second writer may reuse one.
    let mut sequence = current
        .file_name()
        .and_then(OsStr::to_str)
        .and_then(|name| name.strip_prefix("generation-"))
        .and_then(|n| n.parse::<u64>().ok())
        .unwrap_or(0);
    let next = loop {
        sequence = sequence
            .checked_add(1)
            .context("generation number overflow")?;
        let name = format!("generation-{sequence}");
        match store.join(&name).symlink_metadata() {
            Ok(_) => continue,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => break name,
            Err(e) => return Err(e.into()),
        }
    };
    let receipt = close_locked(
        &saved.archive,
        &saved.checkpoint,
        &saved.layers,
        &store.join(&next),
        saved.base_metadata.as_deref(),
        Some(&saved.base_sha256),
        false,
    )?;
    if receipt["outcome"] == "checkpointed" {
        let stage = tempfile::Builder::new()
            .prefix(".anton-switch-")
            .permissions(fs::Permissions::from_mode(0o700))
            .tempdir_in(&store)?;
        let link = stage.path().join("next");
        std::os::unix::fs::symlink(&next, &link)?;
        fs::rename(link, store.join("current"))?;
        store_fd.sync_all()?;
    }
    println!("{receipt}");
    Ok(())
}
