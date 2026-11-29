use super::{
    bound_archive, check_xattrs, metadata, pack_entries, upper_path, Archive, ArtifactMetadata,
    PackEntry, PackMode,
};
use anyhow::{ensure, Context, Result};
use rustix::fs::{
    fstatfs, ioctl_getflags, openat2, seek, statat, AtFlags, Dir, FileType, Mode, OFlags,
    ResolveFlags, SeekFrom, CWD,
};
use rustix::io::Errno;
use std::{
    collections::{BTreeMap, BTreeSet},
    ffi::{OsStr, OsString},
    fmt,
    fs::{self, File, Metadata},
    os::{
        fd::AsRawFd,
        unix::{ffi::OsStrExt, fs::MetadataExt},
    },
    path::{Path, PathBuf},
    time::{Instant, SystemTime},
};

const FILE: OFlags = OFlags::RDONLY
    .union(OFlags::CLOEXEC)
    .union(OFlags::NOATIME)
    .union(OFlags::NONBLOCK);
const DIR: OFlags = FILE.union(OFlags::DIRECTORY);
const RELATIVE: ResolveFlags = ResolveFlags::NO_SYMLINKS
    .union(ResolveFlags::BENEATH)
    .union(ResolveFlags::NO_XDEV);
const MAX_NODES: usize = 100_000;
const MAX_DEPTH: usize = 128;

#[derive(Debug)]
pub(super) struct Unsupported(String);

impl fmt::Display for Unsupported {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "unsupported detached upper: {}", self.0)
    }
}
impl std::error::Error for Unsupported {}

pub(super) fn unsupported(message: impl Into<String>) -> anyhow::Error {
    Unsupported(message.into()).into()
}

pub(super) fn is_unsupported(error: &anyhow::Error) -> bool {
    error.is::<Unsupported>()
}

fn uid() -> u32 {
    unsafe { libc::geteuid() }
}
fn gid() -> u32 {
    unsafe { libc::getegid() }
}

#[derive(PartialEq, Eq)]
struct Identity {
    device: u64,
    inode: u64,
    mode: u32,
    owner: (u32, u32),
    length: u64,
    links: u64,
    modified: (i64, i64),
    changed: (i64, i64),
}

impl From<Metadata> for Identity {
    fn from(m: Metadata) -> Self {
        Self {
            device: m.dev(),
            inode: m.ino(),
            mode: m.mode(),
            owner: (m.uid(), m.gid()),
            length: m.size(),
            links: m.nlink(),
            modified: (m.mtime(), m.mtime_nsec()),
            changed: (m.ctime(), m.ctime_nsec()),
        }
    }
}

fn open_dir(path: &Path) -> Result<File> {
    Ok(File::from(openat2(
        CWD,
        path,
        DIR,
        Mode::empty(),
        ResolveFlags::NO_SYMLINKS,
    )?))
}

fn open_beneath(fd: &File, relative: &Path, flags: OFlags) -> Result<File> {
    Ok(File::from(openat2(
        fd,
        relative,
        flags,
        Mode::empty(),
        RELATIVE,
    )?))
}

fn names(fd: &File) -> Result<impl Iterator<Item = Result<OsString>>> {
    Ok(Dir::read_from(fd)?.filter_map(|entry| match entry {
        Ok(entry) if matches!(entry.file_name().to_bytes(), b"." | b"..") => None,
        Ok(entry) => Some(Ok(
            OsStr::from_bytes(entry.file_name().to_bytes()).to_owned()
        )),
        Err(error) => Some(Err(error.into())),
    }))
}

fn path_type(fd: &File, name: &OsStr) -> Result<FileType> {
    Ok(FileType::from_raw_mode(
        statat(fd, name, AtFlags::SYMLINK_NOFOLLOW)?.st_mode,
    ))
}

fn ordinal<'a>(name: &'a str, prefix: &str) -> Option<&'a str> {
    let tail = name.strip_prefix(prefix)?;
    (tail.len() == 2 && tail.bytes().all(|byte| byte.is_ascii_digit())).then_some(tail)
}

fn fd_path(file: &File) -> PathBuf {
    PathBuf::from(format!("/proc/self/fd/{}", file.as_raw_fd()))
}

struct Projection<'a> {
    directories: BTreeMap<String, metadata::Metadata>,
    files: BTreeMap<&'a str, &'a super::archive::Item>,
}

impl<'a> Projection<'a> {
    fn new(archive: &'a Archive, digest: &[u8; 32], base_metadata: Option<&Path>) -> Result<Self> {
        let mut files = BTreeMap::new();
        let mut names = BTreeSet::new();
        for item in &archive.index.items {
            let mut components = item.path.split('/');
            let tree = components.next().unwrap();
            ensure!(
                ordinal(tree, "tree-").is_some() && components.next() == Some("target"),
                "base has an invalid target projection"
            );
            ensure!(
                components.clone().next().is_some()
                    && components.all(|part| !matches!(part, "" | "." | "..")
                        && part.len() <= 255
                        && !part.contains('\0')),
                "base has an unsafe artifact path"
            );
            ensure!(
                item.path.matches('/').count() <= MAX_DEPTH,
                "base projection depth limit exceeded"
            );
            ensure!(
                files.insert(item.path.as_str(), item).is_none(),
                "duplicate base artifact"
            );
            for (at, _) in item.path.match_indices('/') {
                names.insert(&item.path[..at]);
            }
        }
        ensure!(
            names.len() + files.len() <= MAX_NODES,
            "base projection entry limit exceeded"
        );
        ensure!(
            names.iter().all(|name| !files.contains_key(*name)),
            "base file/directory conflict"
        );
        let mut directories = BTreeMap::new();
        if let Some(path) = base_metadata {
            let file = openat2(CWD, path, FILE, Mode::empty(), ResolveFlags::NO_SYMLINKS)?;
            let file_path = File::from(file);
            let info = file_path.metadata()?;
            ensure!(info.is_file(), "base metadata must be a regular file");
            let before = Identity::from(info);
            let side = metadata::Sidecar::open(&fd_path(&file_path))?;
            ensure!(
                Identity::from(file_path.metadata()?) == before,
                "base metadata changed while loading"
            );
            side.verify_digest(digest)?;
            ensure!(
                side.directories.len() == names.len() && side.files.len() == files.len(),
                "base metadata projection counts differ"
            );
            for (name, attributes) in names.into_iter().zip(side.directories) {
                directories.insert(name.to_owned(), attributes);
            }
        } else {
            for name in names {
                directories.insert(
                    name.to_owned(),
                    metadata::Metadata {
                        mode: 0o755,
                        mtime: SystemTime::UNIX_EPOCH,
                    },
                );
            }
        }
        Ok(Self { directories, files })
    }
}

#[derive(Clone, Copy)]
enum UpperFilesystem {
    Ext4,
    Btrfs,
}

impl UpperFilesystem {
    fn detect(root: &File) -> Result<Self> {
        match fstatfs(root)?.f_type as u32 {
            magic if magic == libc::EXT4_SUPER_MAGIC as u32 => Ok(Self::Ext4),
            magic if magic == libc::BTRFS_SUPER_MAGIC as u32 => Ok(Self::Btrfs),
            _ => Err(unsupported(
                "filesystem has no qualified inode flag and sparse layout checks",
            )),
        }
    }

    fn check_flags(self, file: &File, directory: bool) -> Result<()> {
        // Linux FS_EXTENT_FL and FS_INDEX_FL describe the ext4 representation,
        // not user inode policy. Hash indexes are only meaningful on directories.
        const EXTENTS: u32 = 0x0008_0000;
        const DIR_INDEX: u32 = 0x0000_1000;
        let flags = match ioctl_getflags(file) {
            Ok(value) => value.bits(),
            Err(Errno::NOTTY | Errno::OPNOTSUPP | Errno::NOSYS | Errno::INVAL) => {
                return Err(unsupported("filesystem does not expose inode flags"));
            }
            Err(error) => return Err(error).context("reading upper inode flags"),
        };
        let allowed = match self {
            Self::Ext4 if directory => EXTENTS | DIR_INDEX,
            Self::Ext4 => EXTENTS,
            Self::Btrfs => 0,
        };
        if flags & !allowed != 0 {
            return Err(unsupported(format!(
                "unsupported inode flags {:#x}",
                flags & !allowed
            )));
        }
        // Older ext drivers share ext4's filesystem magic. Only accept an
        // extent-backed file, for which the SEEK_HOLE check is meaningful.
        if matches!(self, Self::Ext4) && !directory && flags & EXTENTS == 0 {
            return Err(unsupported("ext regular file is not extent-backed"));
        }
        Ok(())
    }
}

fn confirm_dense(file: &File, length: u64) -> Result<()> {
    if length == 0 {
        return Ok(());
    }
    let first_hole = match seek(file, SeekFrom::Hole(0)) {
        Ok(offset) => offset,
        Err(Errno::INVAL | Errno::OPNOTSUPP | Errno::NOSYS) => {
            return Err(unsupported("filesystem does not support SEEK_HOLE"));
        }
        Err(error) => return Err(error).context("checking upper sparse layout"),
    };
    // Values beyond the observed EOF mean the file changed while opening it.
    ensure!(
        first_hole <= length,
        "upper size changed during sparse layout check"
    );
    if first_hole < length {
        return Err(unsupported("sparse upper file"));
    }
    // Decode reads this same open descriptor from the beginning.
    seek(file, SeekFrom::Start(0)).context("rewinding checked upper file")?;
    Ok(())
}

pub(super) struct Plan {
    root_path: PathBuf,
    root: File,
    filesystem: UpperFilesystem,
    snapshots: BTreeMap<PathBuf, Identity>,
    changes: Vec<PackEntry>,
    roots: IdleRoots,
}

impl Plan {
    fn new(upper: &Path, projection: &Projection<'_>) -> Result<Self> {
        let root = open_dir(upper)?;
        let root_path = fs::read_link(fd_path(&root))?;
        super::managed_close::check_detached(&root_path)?;
        let filesystem = UpperFilesystem::detect(&root)?;
        let mut plan = Self {
            root_path,
            root,
            filesystem,
            snapshots: BTreeMap::new(),
            changes: Vec::new(),
            roots: BTreeMap::new(),
        };
        let root_meta = plan.root.metadata()?;
        ensure!(
            root_meta.uid() == uid() && root_meta.gid() == gid(),
            "detached layer root must be caller-owned"
        );
        check_xattrs(&plan.root, true, false)?;
        plan.snapshots.insert(PathBuf::new(), root_meta.into());
        let mut work = Vec::new();
        for name in names(&plan.root)? {
            let name = name?;
            let name_str = name
                .to_str()
                .ok_or_else(|| unsupported("non-UTF-8 layer name"))?;
            if let Some(number) = ordinal(name_str, "upper-") {
                let relative = Path::new(&name);
                let projected = format!("tree-{number}/target");
                plan.scan_upper(relative, &projected, projection, 0)?;
                let attrs = projection.directories[&projected];
                plan.roots.insert(projected, (attrs.mode, attrs.mtime));
            } else if ordinal(name_str, "work-").is_some() {
                work.push(name);
            } else {
                return Err(unsupported(format!("unexpected layer entry {name_str}")));
            }
        }
        for name in work {
            let label = name.to_str().unwrap();
            if !plan
                .roots
                .contains_key(&format!("tree-{}/target", &label[5..]))
            {
                return Err(unsupported(format!("work directory has no upper: {label}")));
            }
            plan.scan_work(Path::new(&name))?;
        }
        plan.confirm()?;
        Ok(plan)
    }

    fn remember(&mut self, path: &Path, metadata: Metadata) -> Result<()> {
        if self.snapshots.len() >= MAX_NODES {
            return Err(unsupported("detached layer entry limit exceeded"));
        }
        ensure!(
            self.snapshots
                .insert(path.to_owned(), metadata.into())
                .is_none(),
            "duplicate scanned path"
        );
        Ok(())
    }

    fn scan_upper(
        &mut self,
        relative: &Path,
        projected: &str,
        projection: &Projection<'_>,
        depth: usize,
    ) -> Result<()> {
        if depth > MAX_DEPTH {
            return Err(unsupported("layer path exceeds depth limit"));
        }
        let attributes = projection
            .directories
            .get(projected)
            .ok_or_else(|| unsupported(format!("directory absent from base {projected}")))?;
        let dir_type = path_type(&self.root, relative.as_os_str())?;
        if dir_type != FileType::Directory {
            return Err(unsupported(format!(
                "expected upper directory {}",
                relative.display()
            )));
        }
        let dir = open_beneath(&self.root, relative, DIR)?;
        let meta = dir.metadata()?;
        let mtime = attributes.mtime.duration_since(SystemTime::UNIX_EPOCH)?;
        if (
            meta.uid(),
            meta.gid(),
            meta.mode() & 0o7777,
            meta.mtime(),
            meta.mtime_nsec(),
        ) != (
            uid(),
            gid(),
            u32::from(attributes.mode),
            mtime.as_secs() as i64,
            i64::from(mtime.subsec_nanos()),
        ) {
            return Err(unsupported(format!(
                "directory mode, ownership or mtime differs: {projected}"
            )));
        }
        self.filesystem
            .check_flags(&dir, true)
            .and_then(|()| check_xattrs(&dir, true, depth == 0))
            .with_context(|| format!("checking directory {projected}"))?;
        self.remember(relative, meta)?;
        for name in names(&dir)? {
            let name = name?;
            let part = name
                .to_str()
                .ok_or_else(|| unsupported("non-UTF-8 upper path"))?;
            let child_path = relative.join(&name);
            let child = format!("{projected}/{part}");
            match path_type(&dir, &name)? {
                FileType::Directory => {
                    self.scan_upper(&child_path, &child, projection, depth + 1)?
                }
                FileType::RegularFile => {
                    let item = projection
                        .files
                        .get(child.as_str())
                        .ok_or_else(|| unsupported(format!("file absent from base: {child}")))?;
                    let pinned =
                        open_beneath(&self.root, &child_path, OFlags::PATH | OFlags::CLOEXEC)?;
                    let info = pinned.metadata()?;
                    ensure!(info.is_file(), "upper entry changed type: {child}");
                    if info.nlink() != 1 {
                        return Err(unsupported(format!("hard-linked upper file {child}")));
                    }
                    ArtifactMetadata::capture(&info)
                        .map_err(|error| unsupported(format!("{child}: {error:#}")))?;
                    let bytes = usize::try_from(info.len())?;
                    if bytes > super::archive::MAX_FILE {
                        return Err(unsupported(format!(
                            "upper file exceeds size limit: {child}"
                        )));
                    }
                    let file = open_beneath(&self.root, &child_path, FILE)?;
                    ensure!(
                        Identity::from(file.metadata()?) == Identity::from(info.clone()),
                        "upper replaced during inspection: {child}"
                    );
                    self.filesystem
                        .check_flags(&file, false)
                        .and_then(|()| check_xattrs(&file, false, false))
                        .with_context(|| format!("checking file {child}"))?;
                    self.remember(&child_path, info)?;
                    self.changes.push(PackEntry {
                        path: child,
                        before: item.sha256.clone(),
                        after: None,
                        bytes: item.bytes,
                        final_size: bytes,
                    });
                }
                _ => {
                    return Err(unsupported(format!(
                        "symlink, whiteout or special upper entry: {child}"
                    )))
                }
            }
        }
        Ok(())
    }

    fn scan_work(&mut self, relative: &Path) -> Result<()> {
        if path_type(&self.root, relative.as_os_str())? != FileType::Directory {
            return Err(unsupported("work entry must be a directory"));
        }
        let outer = open_beneath(&self.root, relative, DIR)?;
        let attrs = outer.metadata()?;
        ensure!(
            attrs.uid() == uid() && attrs.gid() == gid(),
            "work directory must be caller-owned"
        );
        check_xattrs(&outer, true, false)?;
        self.remember(relative, attrs)?;
        for name in names(&outer)? {
            let name = name?;
            if name != "work" || path_type(&outer, &name)? != FileType::Directory {
                return Err(unsupported("unexpected OverlayFS work entry"));
            }
            let child = relative.join(name);
            let inner = open_beneath(&self.root, &child, DIR)?;
            if names(&inner)?.next().transpose()?.is_some() {
                return Err(unsupported("OverlayFS work directory contains entries"));
            }
            let attrs = inner.metadata()?;
            ensure!(
                attrs.uid() == uid() && attrs.gid() == gid(),
                "work directory must be caller-owned"
            );
            check_xattrs(&inner, true, false)?;
            self.remember(&child, attrs)?;
        }
        Ok(())
    }

    fn inspect_mounts(&self) -> Result<()> {
        super::managed_close::check_detached(&self.root_path)
    }

    fn open_edit(&self, change: &PackEntry) -> Result<File> {
        let path = upper_path(Path::new(""), &change.path)?;
        let file = open_beneath(&self.root, &path, FILE)?;
        ensure!(
            self.snapshots.get(&path) == Some(&Identity::from(file.metadata()?)),
            "upper file changed before capture: {}",
            change.path
        );
        confirm_dense(&file, change.final_size as u64)
            .with_context(|| format!("checking sparse layout for {}", change.path))?;
        Ok(file)
    }

    pub(super) fn confirm(&self) -> Result<()> {
        self.inspect_mounts()?;
        ensure!(
            self.snapshots.get(Path::new(""))
                == Some(&Identity::from(open_dir(&self.root_path)?.metadata()?)),
            "detached layer root changed"
        );
        for (path, identity) in &self.snapshots {
            if !path.as_os_str().is_empty() {
                let pinned = open_beneath(&self.root, path, OFlags::PATH | OFlags::CLOEXEC)?;
                ensure!(
                    Identity::from(pinned.metadata()?) == *identity,
                    "detached layer changed during capture: {}",
                    path.display()
                );
            }
        }
        Ok(())
    }

    fn empty_uppers(&self) -> bool {
        !self.roots.is_empty()
            && self.snapshots.keys().all(|path| {
                let mut components = path.iter();
                !components
                    .next()
                    .and_then(OsStr::to_str)
                    .is_some_and(|name| {
                        ordinal(name, "upper-").is_some() && components.next().is_some()
                    })
            })
    }

    pub(super) fn roots(&self) -> &IdleRoots {
        &self.roots
    }
}

pub(super) type IdleRoots = BTreeMap<String, (u16, SystemTime)>;

pub(super) struct Capture {
    pub(super) stats: serde_json::Value,
    pub(super) roots: IdleRoots,
    pub(super) empty_uppers: bool,
}

pub(super) fn clean_layers(
    digest: &[u8; 32],
    archive: &Archive,
    layers: &Path,
    base_metadata: Option<&Path>,
) -> Result<Plan> {
    let projection = Projection::new(archive, digest, base_metadata)?;
    let plan = Plan::new(layers, &projection)?;
    ensure!(
        plan.changes.is_empty(),
        "source generation has native payload; run close-next first"
    );
    Ok(plan)
}

pub(super) fn still_idle(layers: &Path, roots: &IdleRoots) -> Result<bool> {
    // An empty file projection makes any upper payload or child directory take the
    // ordinary path. Plan also checks mountinfo, ownership, flags, xattrs, and workdirs.
    let projection = Projection {
        directories: roots
            .iter()
            .map(|(name, &(mode, mtime))| (name.clone(), metadata::Metadata { mode, mtime }))
            .collect(),
        files: BTreeMap::new(),
    };
    let plan = Plan::new(layers, &projection)?;
    if !plan.empty_uppers() || plan.roots != *roots {
        return Ok(false);
    }
    plan.confirm()?;
    Ok(true)
}

pub(super) fn run_bound(
    digest: [u8; 32],
    archive: &mut Archive,
    upper: &Path,
    output: &Path,
    base_metadata: Option<&Path>,
) -> Result<Capture> {
    let start = Instant::now();
    let name = output
        .file_name()
        .context("checkpoint output must be a new file")?;
    let parent = output
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let parent = File::from(openat2(
        CWD,
        parent,
        DIR - OFlags::NOATIME,
        Mode::empty(),
        ResolveFlags::NO_SYMLINKS,
    )?);
    let parent_path = fd_path(&parent);
    ensure!(
        matches!(
            statat(&parent, name, AtFlags::SYMLINK_NOFOLLOW),
            Err(rustix::io::Errno::NOENT)
        ),
        "checkpoint output exists or is inaccessible"
    );
    let projection = Projection::new(archive, &digest, base_metadata)?;
    let plan = Plan::new(upper, &projection)?;
    ensure!(
        !fs::read_link(&parent_path)?.starts_with(&plan.root_path),
        "checkpoint output is in the detached layer"
    );
    let stats = pack_entries(
        digest,
        archive,
        &plan.changes,
        &parent_path.join(name),
        PackMode::MetadataWithPeers,
        start,
        |entry| plan.open_edit(entry),
        || plan.confirm(),
    );
    let stats = stats.map_err(|error| {
        if matches!(
            error.to_string().as_str(),
            "checkpoint exceeds size cap" | "checkpoint exceeds recipe reference limit"
        ) {
            unsupported(error.to_string())
        } else {
            error
        }
    })?;
    Ok(Capture {
        stats,
        empty_uppers: plan.changes.is_empty() && plan.empty_uppers(),
        roots: plan.roots,
    })
}

pub(super) fn run(
    base: &Path,
    upper: &Path,
    output: &Path,
    base_metadata: Option<&Path>,
) -> Result<()> {
    let (digest, mut archive) = bound_archive(base)?;
    let captured = run_bound(digest, &mut archive, upper, output, base_metadata)?;
    println!("{}", captured.stats);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{symlink, FileExt, PermissionsExt};

    const FIRST: &str = "tree-00/target/debug/deps/one.rmeta";
    const SECOND: &str = "tree-00/target/debug/deps/two.rlib";

    fn base(path: &Path) -> Result<()> {
        let mut body = Vec::new();
        let mut items = Vec::new();
        let mut chunks = Vec::new();
        for (index, name) in [FIRST, SECOND].into_iter().enumerate() {
            let data = vec![index as u8 + 13; 128];
            chunks.push(serde_json::json!({"offset":body.len(),"stored":128,"raw":128}));
            items.push(serde_json::json!({"path":name,"bytes":128,"recipe":index,
                "sha256":super::super::hex(super::super::hash(&data))}));
            body.extend(data);
        }
        let offset = body.len() as u64;
        body.extend(serde_json::to_vec(
            &serde_json::json!({"items":items,"recipes":[[0],[1]],"chunks":chunks}),
        )?);
        body.extend(offset.to_le_bytes());
        body.extend(0u64.to_le_bytes());
        body.extend(b"ANTLAB03");
        fs::write(path, body)?;
        Ok(())
    }

    fn default_dirs(layers: &Path) -> Result<()> {
        for name in ["upper-00", "upper-00/debug", "upper-00/debug/deps"] {
            let dir = File::open(layers.join(name))?;
            dir.set_permissions(fs::Permissions::from_mode(0o755))?;
            dir.set_times(fs::FileTimes::new().set_modified(SystemTime::UNIX_EPOCH))?;
        }
        Ok(())
    }

    fn fixture() -> Result<(tempfile::TempDir, PathBuf, PathBuf)> {
        let root = tempfile::tempdir()?;
        let base_path = root.path().join("base");
        base(&base_path)?;
        let layers = root.path().join("layers");
        fs::create_dir_all(layers.join("upper-00/debug/deps"))?;
        fs::create_dir(layers.join("work-00"))?;
        default_dirs(&layers)?;
        Ok((root, base_path, layers))
    }

    #[test]
    fn auto_and_explicit_emit_identical_verified_edit_records() -> Result<()> {
        let (tmp, path, layers) = fixture()?;
        let new = vec![19; 150];
        let old = vec![14; 128];
        let modified = upper_path(&layers, FIRST)?;
        let touched = upper_path(&layers, SECOND)?;
        fs::write(&modified, &new)?;
        fs::write(&touched, &old)?;
        let file = File::open(&touched)?;
        file.set_permissions(fs::Permissions::from_mode(0o750))?;
        let stamp = SystemTime::UNIX_EPOCH + std::time::Duration::from_nanos(9987);
        file.set_times(fs::FileTimes::new().set_modified(stamp))?;
        default_dirs(&layers)?;
        let digest_of = |data| super::super::hex(super::super::hash(data));
        let manifest = tmp.path().join("expected");
        fs::write(
            &manifest,
            serde_json::to_vec(&serde_json::json!([
                {"path":FIRST, "before":digest_of(&[13;128]), "after":digest_of(&new), "bytes":128, "after_bytes":150},
                {"path":SECOND, "before":digest_of(&old), "after":digest_of(&old), "bytes":128}
            ]))?,
        )?;
        let auto = tmp.path().join("auto");
        let explicit = tmp.path().join("explicit");
        run(&path, &layers, &auto, None)?;
        super::super::pack(
            &path,
            &layers,
            &manifest,
            &explicit,
            PackMode::MetadataWithPeers,
        )?;
        assert_eq!(fs::read(&auto)?, fs::read(explicit)?);
        let mut view = super::super::ReadView::open(&path, &auto)?;
        assert_eq!(view.read(0, 0, new.len())?, new);
        assert_eq!(view.read(1, 0, old.len())?, old);
        let metadata = view.metadata(1).unwrap();
        assert_eq!(metadata.mode, 0o750);
        assert_eq!(metadata.mtime(), stamp);

        let error = run(&path, &layers, &auto, None).unwrap_err();
        assert!(!is_unsupported(&error));
        Ok(())
    }

    #[test]
    fn native_fallback_is_all_or_nothing_and_unsafe_input_is_an_error() -> Result<()> {
        let (tmp, path, layers) = fixture()?;
        let output = tmp.path().join("new.side");
        let rejects = || {
            let err = run(&path, &layers, &output, None).unwrap_err();
            assert!(is_unsupported(&err), "{err:#}");
            assert!(!output.exists());
        };
        let dir = layers.join("upper-00/debug/deps");
        fs::set_permissions(&dir, fs::Permissions::from_mode(0o700))?;
        rejects();
        default_dirs(&layers)?;

        File::open(&dir)?.set_times(
            fs::FileTimes::new()
                .set_modified(SystemTime::UNIX_EPOCH + std::time::Duration::from_secs(2)),
        )?;
        rejects();
        default_dirs(&layers)?;

        let file = dir.join("new.rlib");
        fs::write(&file, b"addition")?;
        default_dirs(&layers)?;
        rejects();
        fs::remove_file(file)?;
        let link = dir.join("one.rmeta");
        symlink("missing", &link)?;
        default_dirs(&layers)?;
        rejects();
        fs::remove_file(link)?;
        default_dirs(&layers)?;

        let alias = tmp.path().join("layer-alias");
        symlink(&layers, &alias)?;
        let err = run(&path, &alias, &output, None).unwrap_err();
        assert!(!is_unsupported(&err));
        assert!(!output.exists());
        Ok(())
    }

    #[test]
    fn layer_changes_after_planning_are_errors() -> Result<()> {
        let (_tmp, path, layers) = fixture()?;
        let (hash, archive) = bound_archive(&path)?;
        let projection = Projection::new(&archive, &hash, None)?;
        let plan = Plan::new(&layers, &projection)?;
        fs::write(layers.join("upper-00/debug/deps/one.rmeta"), b"concurrent")?;
        let err = plan.confirm().unwrap_err();
        assert!(!is_unsupported(&err));
        assert!(err.to_string().contains("changed"));
        Ok(())
    }

    #[test]
    fn sparse_upper_remains_native() -> Result<()> {
        let (tmp, base, layers) = fixture()?;
        let upper = layers.join("upper-00/debug/deps/one.rmeta");
        let sparse = File::create(&upper)?;
        sparse.set_len(2 << 20)?;
        sparse.write_all_at(&[8; 4096], 0)?;
        sparse.write_all_at(&[9; 4096], (2 << 20) - 4096)?;
        sparse.sync_all()?;
        let hole = seek(&sparse, SeekFrom::Hole(0))?;
        assert!(hole > 0 && hole < sparse.metadata()?.len());
        default_dirs(&layers)?;

        let output = tmp.path().join("checkpoint");
        let error = run(&base, &layers, &output, None).unwrap_err();
        assert!(
            is_unsupported(&error) && format!("{error:#}").contains("sparse upper file"),
            "{error:#}"
        );
        assert!(!output.exists());
        assert_eq!(seek(&sparse, SeekFrom::Hole(0))?, hole);
        Ok(())
    }

    #[test]
    fn nodump_file_and_directory_remain_native() -> Result<()> {
        use rustix::fs::{ioctl_setflags, IFlags};

        let (tmp, base, layers) = fixture()?;
        let directory = layers.join("upper-00/debug/deps");
        let target = directory.join("one.rmeta");
        fs::write(&target, [6; 128])?;
        default_dirs(&layers)?;
        let output = tmp.path().join("checkpoint");
        for path in [&target, &directory] {
            let fd = File::open(path)?;
            let orig = ioctl_getflags(&fd)?;
            ioctl_setflags(&fd, orig | IFlags::NODUMP)?;
            assert!(ioctl_getflags(&fd)?.contains(IFlags::NODUMP));

            let error = run(&base, &layers, &output, None).unwrap_err();
            assert!(
                is_unsupported(&error) && format!("{error:#}").contains("unsupported inode flags"),
                "{error:#}"
            );
            assert!(!output.exists());
            assert!(ioctl_getflags(&fd)?.contains(IFlags::NODUMP));
            ioctl_setflags(&fd, orig)?;
        }
        run(&base, &layers, &output, None)?;
        assert!(output.is_file());
        Ok(())
    }
}
