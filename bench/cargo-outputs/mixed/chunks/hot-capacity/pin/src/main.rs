//! Build a new private Linux OverlayFS generation from verified read-only checkpoint paths.
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    collections::{btree_map::Entry as Directory, BTreeMap, BTreeSet, HashMap},
    env,
    ffi::{CString, OsStr},
    fs::{self, File, Metadata, OpenOptions},
    io::{self, Read, Seek},
    mem::MaybeUninit,
    os::{
        fd::{AsRawFd, FromRawFd},
        unix::{
            ffi::OsStrExt,
            fs::{DirBuilderExt, MetadataExt, OpenOptionsExt},
        },
    },
    path::{Component, Path, PathBuf},
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    files: Vec<Entry>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    path: PathBuf,
    size: u64,
    sha256: String,
    metadata: Attributes,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct Attributes {
    mode: u32,
    uid: u32,
    gid: u32,
    mtime_seconds: i64,
    mtime_nanoseconds: i64,
}

impl Attributes {
    fn from_file(info: &Metadata, directory: bool) -> Result<Self> {
        let mode = info.mode() & 0o7777;
        ensure!(
            mode & 0o7000 == 0,
            "special permission bits are unsupported"
        );
        let required = if directory { 0o700 } else { 0o400 };
        ensure!(mode & required == required, "unsupported owner permissions");
        ensure!(
            info.uid() == unsafe { libc::geteuid() } && info.gid() == unsafe { libc::getegid() },
            "unsupported mapped ownership"
        );
        ensure!(
            (0..1_000_000_000).contains(&info.mtime_nsec()),
            "invalid mtime"
        );
        Ok(Self {
            mode,
            uid: info.uid(),
            gid: info.gid(),
            mtime_seconds: info.mtime(),
            mtime_nanoseconds: info.mtime_nsec(),
        })
    }

    fn apply(&self, file: &File, directory: bool) -> Result<()> {
        let fd = file.as_raw_fd();
        sys(unsafe { libc::fchown(fd, self.uid, self.gid) })?;
        sys(unsafe { libc::fchmod(fd, self.mode) })?;
        let times = [
            libc::timespec {
                tv_sec: 0,
                tv_nsec: libc::UTIME_OMIT,
            },
            libc::timespec {
                tv_sec: self.mtime_seconds,
                tv_nsec: self.mtime_nanoseconds,
            },
        ];
        sys(unsafe { libc::futimens(fd, times.as_ptr()) })?;
        ensure!(
            Self::from_file(&file.metadata()?, directory)? == *self,
            "destination cannot represent source attributes"
        );
        empty_xattrs(file)?;
        file.sync_all()?;
        Ok(())
    }
}

fn sys(result: libc::c_int) -> io::Result<()> {
    if result == -1 {
        Err(io::Error::last_os_error())
    } else {
        Ok(())
    }
}

fn directory(path: &Path) -> io::Result<File> {
    OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_DIRECTORY)
        .open(path)
}

fn open_beneath(root: &File, path: &Path, directory: bool) -> Result<File> {
    let name = CString::new(path.as_os_str().as_bytes())?;
    // libc's non-exhaustive open_how is initialized with its ABI-required zero padding.
    let mut how: libc::open_how = unsafe { std::mem::zeroed() };
    how.flags = (libc::O_CLOEXEC | libc::O_NONBLOCK | libc::O_NOFOLLOW) as u64;
    if directory {
        how.flags |= libc::O_DIRECTORY as u64;
    }
    how.resolve = libc::RESOLVE_BENEATH | libc::RESOLVE_NO_SYMLINKS | libc::RESOLVE_NO_XDEV;
    let fd = unsafe {
        libc::syscall(
            libc::SYS_openat2,
            root.as_raw_fd(),
            name.as_ptr(),
            &how,
            std::mem::size_of_val(&how),
        )
    };
    if fd == -1 {
        return Err(io::Error::last_os_error())
            .with_context(|| format!("opening {}", path.display()));
    }
    Ok(unsafe { File::from_raw_fd(fd as libc::c_int) })
}

fn vfs_mount(root: &File) -> Result<()> {
    let mut info = MaybeUninit::<libc::statfs>::uninit();
    sys(unsafe { libc::fstatfs(root.as_raw_fd(), info.as_mut_ptr()) })?;
    ensure!(
        unsafe { info.assume_init() }.f_type == libc::FUSE_SUPER_MAGIC,
        "expected a FUSE root"
    );
    let mut flags = MaybeUninit::<libc::statvfs>::uninit();
    sys(unsafe { libc::fstatvfs(root.as_raw_fd(), flags.as_mut_ptr()) })?;
    ensure!(
        unsafe { flags.assume_init() }.f_flag & libc::ST_RDONLY != 0,
        "FUSE root must be read-only"
    );
    Ok(())
}

fn empty_xattrs(file: &File) -> Result<()> {
    let bytes = unsafe { libc::flistxattr(file.as_raw_fd(), std::ptr::null_mut(), 0) };
    if bytes < 0 {
        return Err(io::Error::last_os_error()).context("cannot verify empty xattrs");
    }
    ensure!(bytes == 0, "xattrs or ACLs present");
    Ok(())
}

fn fd_path(file: &File) -> PathBuf {
    PathBuf::from(format!("/proc/self/fd/{}", file.as_raw_fd()))
}

fn tree_id(name: &OsStr) -> Result<&str> {
    let name = name.to_str().context("non-UTF-8 tree")?;
    let id = name.strip_prefix("tree-").context("expected tree-NN")?;
    let number: usize = id.parse().context("expected numeric tree ID")?;
    ensure!(format!("{number:02}") == id, "non-canonical tree ID");
    Ok(id)
}

fn split_path(path: &Path) -> Result<(&str, PathBuf)> {
    let mut parts = path.components();
    let Some(Component::Normal(tree)) = parts.next() else {
        anyhow::bail!("expected tree-NN/target/file")
    };
    let id = tree_id(tree)?;
    ensure!(
        parts.next() == Some(Component::Normal(OsStr::new("target"))),
        "expected target path"
    );
    let relative: PathBuf = parts.clone().collect();
    ensure!(
        !relative.as_os_str().is_empty()
            && relative
                .components()
                .all(|part| matches!(part, Component::Normal(_))),
        "invalid artifact path"
    );
    ensure!(
        PathBuf::from(tree)
            .join("target")
            .join(&relative)
            .as_os_str()
            == path.as_os_str(),
        "artifact path must be canonical"
    );
    Ok((id, relative))
}

fn digest(file: &mut File) -> Result<String> {
    file.rewind()?;
    let mut hash = Sha256::new();
    io::copy(file, &mut hash)?;
    file.rewind()?;
    Ok(format!("{:x}", hash.finalize()))
}

fn clone_into(destination: &File, donor: &File) -> Result<bool> {
    if let Err(error) =
        sys(unsafe { libc::ioctl(destination.as_raw_fd(), libc::FICLONE, donor.as_raw_fd()) })
    {
        match error.raw_os_error() {
            Some(libc::EOPNOTSUPP | libc::ENOTTY | libc::EINVAL | libc::EXDEV | libc::ENOSYS) => {
                destination.set_len(0)?;
                return Ok(false);
            }
            _ => return Err(error).context("FICLONE"),
        }
    }
    Ok(true)
}

fn publish(parent: &File, temporary: &OsStr, final_name: &OsStr) -> Result<()> {
    let temporary = CString::new(temporary.as_bytes())?;
    let final_name = CString::new(final_name.as_bytes())?;
    let dir = parent.as_raw_fd();
    sys(unsafe {
        libc::renameat2(
            dir,
            temporary.as_ptr(),
            dir,
            final_name.as_ptr(),
            libc::RENAME_NOREPLACE,
        )
    })
    .context("publishing layers with exclusive rename")?;
    parent
        .sync_all()
        .context("layers published, but parent directory sync failed")?;
    Ok(())
}

fn require_private_parent(parent: &File) -> Result<()> {
    let metadata = parent.metadata()?;
    ensure!(
        metadata.uid() == unsafe { libc::geteuid() } && metadata.mode() & 0o077 == 0,
        "output parent must be owned by the current user and private (0700)"
    );
    Ok(())
}

fn prepare(lower: &File, staging: &Path, manifest: Manifest) -> Result<serde_json::Value> {
    let mut trees = BTreeSet::new();
    for entry in fs::read_dir(fd_path(lower))? {
        let entry = entry?;
        let name = entry.file_name();
        let id = tree_id(&name)?;
        open_beneath(lower, &PathBuf::from(&name).join("target"), true)?;
        trees.insert(id.to_owned());
        fs::create_dir(staging.join(format!("upper-{id}")))?;
        fs::create_dir(staging.join(format!("work-{id}")))?;
    }
    ensure!(!trees.is_empty(), "no checkpoint trees");
    ensure!(!manifest.files.is_empty(), "no files selected");
    let mut candidates = HashMap::<(u64, String), PathBuf>::new();
    let mut directories = BTreeMap::<PathBuf, Attributes>::new();
    let mut seen = BTreeSet::new();
    let mut records = Vec::new();
    for entry in manifest.files {
        let (id, relative) = split_path(&entry.path)?;
        ensure!(trees.contains(id), "selected tree absent");
        ensure!(seen.insert(entry.path.clone()), "duplicate pin");
        let upper = staging.join(format!("upper-{id}"));
        let base = PathBuf::from(format!("tree-{id}/target"));
        let mut source = open_beneath(lower, &entry.path, false)?;
        let info = source.metadata()?;
        ensure!(
            info.is_file() && info.nlink() == 1,
            "expected a single-link regular file"
        );
        ensure!(
            info.len() == entry.size && Attributes::from_file(&info, false)? == entry.metadata,
            "selected path size or attributes differ: {}",
            entry.path.display()
        );
        empty_xattrs(&source)?;
        ensure!(
            digest(&mut source)? == entry.sha256,
            "selected path SHA-256 differs: {}",
            entry.path.display()
        );

        if let Directory::Vacant(entry) = directories.entry(upper.clone()) {
            let target = open_beneath(lower, &base, true)?;
            empty_xattrs(&target)?;
            entry.insert(Attributes::from_file(&target.metadata()?, true)?);
        }
        let mut ancestor = PathBuf::new();
        for component in relative.parent().context("missing parent")?.components() {
            ancestor.push(component);
            let output = upper.join(&ancestor);
            if let Directory::Vacant(entry) = directories.entry(output.clone()) {
                let lower_dir = open_beneath(lower, &base.join(&ancestor), true)?;
                let attributes = Attributes::from_file(&lower_dir.metadata()?, true)?;
                empty_xattrs(&lower_dir)?;
                fs::DirBuilder::new().mode(0o700).create(&output)?;
                entry.insert(attributes);
            }
        }
        let output = upper.join(&relative);
        let mut destination = OpenOptions::new()
            .create_new(true)
            .read(true)
            .write(true)
            .mode(0o600)
            .open(&output)?;
        let key = (entry.size, entry.sha256.clone());
        let cloned = if let Some(donor) = candidates.get(&key) {
            clone_into(&destination, &File::open(donor)?)?
        } else {
            false
        };
        if !cloned {
            ensure!(
                io::copy(&mut source, &mut destination)? == entry.size,
                "file size changed while copying"
            );
        }
        let published = destination.metadata()?;
        ensure!(
            published.nlink() == 1
                && published.len() == entry.size
                && digest(&mut destination)? == entry.sha256,
            "staged artifact verification failed"
        );
        entry.metadata.apply(&destination, false)?;
        candidates.entry(key).or_insert(output);
        records.push(serde_json::json!({"path": entry.path, "size": entry.size,
            "sha256": entry.sha256, "metadata": entry.metadata, "reflink": cloned}));
    }
    // Children have been fully written; restore directory mtimes from deepest to shallowest.
    for (path, attributes) in directories.iter().rev() {
        attributes.apply(&directory(path)?, true)?;
    }
    for id in &trees {
        directory(&staging.join(format!("upper-{id}")))?.sync_all()?;
        directory(&staging.join(format!("work-{id}")))?.sync_all()?;
    }
    directory(staging)?.sync_all()?;
    Ok(serde_json::json!({"trees": trees.len(), "files": records}))
}

fn main() -> Result<()> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    ensure!(
        args.len() == 3,
        "usage: anton-pin READ_ONLY_FUSE_ROOT VERIFIED_MANIFEST PRIVATE_PARENT/NEW_LAYERS"
    );
    let lower = directory(Path::new(&args[0])).context("opening checkpoint root")?;
    vfs_mount(&lower)?;
    let mut encoded = Vec::new();
    File::open(&args[1])?
        .take((1 << 20) + 1)
        .read_to_end(&mut encoded)?;
    ensure!(encoded.len() <= 1 << 20, "manifest exceeds 1 MiB");
    let manifest: Manifest = serde_json::from_slice(&encoded)?;
    let output = Path::new(&args[2]);
    let parent = directory(output.parent().context("output needs a private parent")?)?;
    require_private_parent(&parent)?;
    let name = output.file_name().context("output needs a final name")?;
    let parent_path = fd_path(&parent);
    ensure!(
        !parent_path.join(name).try_exists()?,
        "destination already exists"
    );
    let temporary = tempfile::Builder::new()
        .prefix(".anton-pin-")
        .tempdir_in(parent_path)?;
    let mut result = prepare(&lower, temporary.path(), manifest)?;
    publish(
        &parent,
        temporary
            .path()
            .file_name()
            .context("missing staging name")?,
        name,
    )?;
    result["manifest_sha256"] = serde_json::json!(format!("{:x}", Sha256::digest(&encoded)));
    println!("{}", serde_json::to_string_pretty(&result)?);
    Ok(())
}
