use super::{auto_capture, check_xattrs, compose, put, read_records};
use anyhow::{ensure, Context, Result};
use rustix::fs::{flock, renameat_with, FlockOperation, RenameFlags};
use serde::{Deserialize, Serialize};
use serde_json::json;
use sha2::{Digest, Sha256};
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

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
pub(super) struct FileIdentity {
    dev: u64,
    ino: u64,
    size: u64,
    mode: u32,
    uid: u32,
    gid: u32,
    mtime: (i64, i64),
    ctime: (i64, i64),
}

impl From<&fs::Metadata> for FileIdentity {
    fn from(info: &fs::Metadata) -> Self {
        Self {
            dev: info.dev(),
            ino: info.ino(),
            size: info.size(),
            mode: info.mode(),
            uid: info.uid(),
            gid: info.gid(),
            mtime: (info.mtime(), info.mtime_nsec()),
            ctime: (info.ctime(), info.ctime_nsec()),
        }
    }
}

#[derive(Deserialize, Serialize)]
struct IdleProof {
    archive: FileIdentity,
    roots: auto_capture::IdleRoots,
}

#[derive(Deserialize, Serialize)]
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
    idle_proof: Option<IdleProof>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) verity_proof: Option<super::verity::Proof>,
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
fn fresh_layers(roots: &auto_capture::IdleRoots, destination: &Path) -> Result<()> {
    private_dir(destination)?;
    for (projected, &(mode, mtime)) in roots {
        let ordinal = projected
            .strip_prefix("tree-")
            .and_then(|path| path.strip_suffix("/target"))
            .context("invalid validated upper root")?;
        let path = destination.join(format!("upper-{ordinal}"));
        private_dir(&path)?;
        let dir = File::open(&path)?;
        dir.set_permissions(fs::Permissions::from_mode(mode.into()))?;
        dir.set_times(FileTimes::new().set_modified(mtime))?;
        let made = dir.metadata()?;
        ensure!(
            made.uid() == unsafe { libc::geteuid() }
                && made.gid() == unsafe { libc::getegid() }
                && made.mode() & 0o7777 == u32::from(mode)
                && made.modified()? == mtime,
            "new upper cannot represent original root attributes"
        );
        check_xattrs(&dir, true, true)?;
        dir.sync_all()?;
        let work = destination.join(format!("work-{ordinal}"));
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
    let (digest, mut archive, archive_identity, verity_proof) =
        super::full_archive_from_file(super::source(base)?, true)?;
    let base_sha256 = super::hex(digest);
    ensure!(
        expected_digest.is_none_or(|expected| expected == base_sha256),
        "reopen archive changed"
    );
    let capture = auto_capture::run_bound(digest, &mut archive, layers, &delta, base_metadata);
    let compacted = capture.and_then(|captured| {
        if captured.stats["files"].as_u64() == Some(0) {
            return Ok((None, captured.empty_uppers.then_some(captured.roots)));
        }
        compose::combine(
            digest,
            &archive,
            previous,
            &delta,
            &stage.path().join("checkpoint"),
        )?;
        fresh_layers(&captured.roots, &stage.path().join("layers"))?;
        Ok((Some(captured.stats), Some(captured.roots)))
    });
    if delta.try_exists()? {
        fs::remove_file(&delta)?;
    }
    let (outcome, detail, idle_roots) = match compacted {
        Ok((Some(stats), roots)) => ("checkpointed", stats, roots),
        Ok((None, roots)) => ("unchanged", json!({"files": 0}), roots),
        Err(e) if auto_capture::is_unsupported(&e) => {
            ("retained", json!({"reason": e.to_string()}), None)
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
    let idle_proof = idle_roots.map(|roots| IdleProof {
        archive: archive_identity,
        roots,
    });
    let receipt = json!({
        "format": 1, "outcome": outcome, "idle_proof": idle_proof, "archive": base, "base_metadata": base_metadata,
        "base_sha256": base_sha256, "verity_proof": verity_proof, "metadata_checksum": base_metadata.map(trailer).transpose()?,
        "checkpoint": selected, "checkpoint_checksum": trailer(&side_path)?,
        "layers": writable, "layers_id": [identity.dev(), identity.ino()], "capture": detail,
    });
    if outcome != "checkpointed" && !publish_if_unchanged {
        return Ok(receipt);
    }
    publish_receipt(stage, &parent, name, &receipt, || Ok(()))?;
    Ok(receipt)
}

fn publish_receipt(
    stage: tempfile::TempDir,
    parent: &Path,
    name: &OsStr,
    receipt: &serde_json::Value,
    ready: impl FnOnce() -> Result<()>,
) -> Result<()> {
    let encoded = serde_json::to_vec_pretty(receipt)?;
    put(&stage.path().join("reopen.json"), &encoded)?;
    put(&stage.path().join("reopen.sha256"), &super::hash(&encoded))?;
    let parent_fd = File::open(parent)?;
    ready()?;
    renameat_with(
        &parent_fd,
        stage
            .path()
            .file_name()
            .context("missing staging directory name")?,
        &parent_fd,
        name,
        RenameFlags::NOREPLACE,
    )?;
    // After rename the old name belongs to nobody. Disarm TempDir so its
    // destructor cannot touch a new directory another closer puts there.
    let _ = stage.keep();
    parent_fd
        .sync_all()
        .context("generation published, syncing parent directory")?;
    Ok(())
}

fn materialize_checkpoint(source: &Path, destination: &Path) -> Result<&'static str> {
    let input = regular(source)?;
    let metadata = input.metadata()?;
    ensure!(
        metadata.len() <= super::RECIPE_SIDE_MAX as u64,
        "checkpoint exceeds size cap"
    );
    // Sharing is appropriate for an app-managed read-only checkpoint on the same filesystem.
    if metadata.mode() & 0o222 == 0 && metadata.uid() == unsafe { libc::geteuid() } {
        match fs::hard_link(source, destination) {
            Ok(()) => {
                let shared = regular(destination)?;
                let current = shared.metadata()?;
                ensure!(
                    (
                        current.dev(),
                        current.ino(),
                        current.mode(),
                        current.len(),
                        current.modified()?
                    ) == (
                        metadata.dev(),
                        metadata.ino(),
                        metadata.mode(),
                        metadata.len(),
                        metadata.modified()?
                    ),
                    "source checkpoint changed while linking"
                );
                shared.sync_all()?;
                return Ok("hardlink");
            }
            Err(error)
                if error.raw_os_error().is_some_and(|code| {
                    matches!(
                        code,
                        libc::EXDEV | libc::EMLINK | libc::EPERM | libc::EOPNOTSUPP
                    )
                }) => {}
            Err(error) => return Err(error).context("linking immutable checkpoint"),
        }
    }
    let mut output = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o400)
        .open(destination)?;
    let copied = std::io::copy(
        &mut input.take((super::RECIPE_SIDE_MAX + 1) as u64),
        &mut output,
    )?;
    ensure!(
        copied == metadata.len(),
        "source checkpoint changed size while copying"
    );
    output.set_permissions(fs::Permissions::from_mode(0o400))?;
    output.sync_all()?;
    Ok("copy")
}

pub(super) fn fork(current: &Path, destination: &Path) -> Result<()> {
    let saved = Reopen::load(current)?;
    let _lock = saved.lock(FlockOperation::NonBlockingLockExclusive)?;
    let name = destination
        .file_name()
        .context("fork destination needs a directory name")?;
    let parent = destination
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."))
        .canonicalize()?;
    let published = parent.join(name);
    ensure!(
        !parent.starts_with(&saved.layers) && !parent.starts_with(fs::canonicalize(current)?),
        "fork destination must be outside the source generation and writable layers"
    );
    match published.symlink_metadata() {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
        Ok(_) => anyhow::bail!("generation already exists"),
        Err(error) => return Err(error.into()),
    }
    let (digest, archive, archive_identity, verity_proof) =
        super::full_archive_from_file(super::source(&saved.archive)?, true)?;
    ensure!(
        super::hex(digest) == saved.base_sha256,
        "reopen archive changed"
    );
    let plan = auto_capture::clean_layers(
        &digest,
        &archive,
        &saved.layers,
        saved.base_metadata.as_deref(),
    )?;
    let stage = tempfile::Builder::new()
        .prefix(".anton-fork-")
        .permissions(fs::Permissions::from_mode(0o700))
        .tempdir_in(&parent)?;
    let staged_sidecar = stage.path().join("checkpoint");
    let backing = materialize_checkpoint(&saved.checkpoint, &staged_sidecar)?;
    let checkpoint_identity = FileIdentity::from(&regular(&staged_sidecar)?.metadata()?);
    let checkpoint_checksum = trailer(&staged_sidecar)?;
    ensure!(
        checkpoint_checksum == saved.checkpoint_checksum,
        "fork checkpoint checksum changed"
    );
    read_records(&staged_sidecar, digest, &archive, |entry, _| {
        ensure!(
            saved.base_metadata.is_none() || entry.metadata.is_some(),
            "fork checkpoint lacks edit metadata"
        );
        Ok(())
    })?;
    let staged_layers = stage.path().join("layers");
    fresh_layers(plan.roots(), &staged_layers)?;
    let layers = staged_layers.symlink_metadata()?;
    let idle_proof = (!plan.roots().is_empty()).then(|| IdleProof {
        archive: archive_identity.clone(),
        roots: plan.roots().clone(),
    });
    let receipt = json!({
        "format": 1, "outcome": "unchanged", "archive": saved.archive, "idle_proof": idle_proof,
        "base_metadata": saved.base_metadata, "base_sha256": saved.base_sha256, "verity_proof": verity_proof,
        "metadata_checksum": saved.metadata_checksum,
        "checkpoint": published.join("checkpoint"), "checkpoint_checksum": checkpoint_checksum,
        "layers": published.join("layers"), "layers_id": [layers.dev(), layers.ino()],
        "capture": {"files": 0, "forked": true, "checkpoint_storage": backing},
    });
    publish_receipt(stage, &parent, name, &receipt, || {
        ensure!(
            FileIdentity::from(&regular(&saved.archive)?.metadata()?) == archive_identity,
            "fork archive changed during verification"
        );
        ensure!(
            FileIdentity::from(&regular(&staged_sidecar)?.metadata()?) == checkpoint_identity,
            "fork checkpoint changed during verification"
        );
        if let (Some(path), Some(expected)) = (&saved.base_metadata, &saved.metadata_checksum) {
            ensure!(
                small_sidecar_matches(path, expected)?,
                "fork base metadata changed during verification"
            );
        }
        plan.confirm()
    })?;
    println!("{receipt}");
    Ok(())
}

// Revalidate the bounded sidecar payloads as well as the pinned trailer values.
fn small_sidecar_matches(path: &Path, expected: &str) -> Result<bool> {
    const MAX_IDLE_SIDECAR: u64 = 4 << 20;
    let mut file = regular(path)?;
    let before = FileIdentity::from(&file.metadata()?);
    if !(32..=MAX_IDLE_SIDECAR).contains(&before.size) {
        return Ok(false);
    }
    let payload = before.size - 32;
    let mut hasher = Sha256::new();
    let size = std::io::copy(&mut (&mut file).take(payload), &mut hasher)?;
    let mut ending = [0; 32];
    file.read_exact(&mut ending)?;
    Ok(size == payload
        && <[u8; 32]>::from(hasher.finalize()) == ending
        && super::hex(ending) == expected
        && FileIdentity::from(&file.metadata()?) == before)
}

fn unchanged_idle(saved: &Reopen) -> Result<bool> {
    let Some(proof) = &saved.idle_proof else {
        return Ok(false);
    };
    let current_base = || -> Result<FileIdentity> {
        Ok(FileIdentity::from(&regular(&saved.archive)?.metadata()?))
    };
    if current_base()? != proof.archive
        || !small_sidecar_matches(&saved.checkpoint, &saved.checkpoint_checksum)?
    {
        return Ok(false);
    }
    if let (Some(path), Some(expected)) = (&saved.base_metadata, &saved.metadata_checksum) {
        if !small_sidecar_matches(path, expected)? {
            return Ok(false);
        }
    }
    Ok(current_base()? == proof.archive && auto_capture::still_idle(&saved.layers, &proof.roots)?)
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
    if unchanged_idle(&saved).unwrap_or(false) {
        let mut response = serde_json::to_value(&saved)?;
        response["outcome"] = json!("unchanged");
        response["capture"] = json!({"files": 0, "idle_fast_path": true});
        println!("{response}");
        return Ok(());
    }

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
