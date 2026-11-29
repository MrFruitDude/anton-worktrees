mod metadata;

use anyhow::{ensure, Context, Result};
use fuser::{
    FileAttr, FileType, Filesystem, MountOption, ReplyAttr, ReplyData, ReplyDirectory, ReplyEntry,
    ReplyOpen, Request,
};
use serde_json::json;
use std::{
    collections::BTreeMap,
    ffi::{OsStr, OsString},
    io::Write,
    os::unix::net::UnixListener,
    path::Path,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
    time::{Duration, SystemTime},
};

#[allow(dead_code)]
mod reader {
    include!(concat!(env!("OUT_DIR"), "/archive.rs"));

    pub(super) struct Reader(Archive);

    impl Reader {
        pub(super) fn open(path: &Path) -> Result<Self> {
            Archive::open(path).map(Self)
        }

        pub(super) fn verify_sidecar(&self, sidecar: &super::metadata::Sidecar) -> Result<()> {
            sidecar.verify_archive(&self.0.file)
        }

        pub(super) fn entries(&self) -> impl Iterator<Item = (&str, usize)> {
            self.0
                .index
                .items
                .iter()
                .map(|item| (item.path.as_str(), item.bytes))
        }

        pub(super) fn read(&mut self, item: usize, offset: usize, size: usize) -> Result<Vec<u8>> {
            self.0.read_at(item, offset, size)
        }
    }
}

const TTL: Duration = Duration::from_secs(300);

#[derive(Default)]
struct Counters {
    opens: AtomicU64,
    reads: AtomicU64,
    bytes: AtomicU64,
    decode_errors: AtomicU64,
}

fn telemetry(path: &Path, counters: Arc<Counters>) -> Result<()> {
    let listener = UnixListener::bind(path)?;
    std::thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { break };
            let stats = json!({
                "opens": counters.opens.load(Ordering::Relaxed),
                "reads": counters.reads.load(Ordering::Relaxed),
                "bytes": counters.bytes.load(Ordering::Relaxed),
                "decode_errors": counters.decode_errors.load(Ordering::Relaxed),
            });
            let _ = writeln!(stream, "{stats}");
        }
    });
    Ok(())
}

struct Node {
    file: Option<usize>,
    bytes: u64,
    parent: u64,
    children: BTreeMap<OsString, u64>,
    metadata: Option<metadata::Metadata>,
}

struct Mount {
    archive: reader::Reader,
    nodes: Vec<Node>,
    counters: Arc<Counters>,
    uid: u32,
    gid: u32,
    no_open: bool,
}

impl Mount {
    fn new(
        archive: reader::Reader,
        sidecar: metadata::Sidecar,
        counters: Arc<Counters>,
        no_open: bool,
    ) -> Result<Self> {
        let mut paths = BTreeMap::new();
        let mut nodes = vec![Node {
            file: None,
            bytes: 0,
            parent: 1,
            children: BTreeMap::new(),
            metadata: None,
        }];
        for (item, (path, size)) in archive.entries().enumerate() {
            let mut parent: u64 = 1;
            let mut parts = path.split('/').peekable();
            let mut full = String::new();
            while let Some(name) = parts.next() {
                ensure!(
                    !name.is_empty()
                        && name != "."
                        && name != ".."
                        && name.len() <= 255
                        && !name.contains('\0'),
                    "unsafe archive path"
                );
                if !full.is_empty() {
                    full.push('/');
                }
                full.push_str(name);
                let final_entry = parts.peek().is_none();
                let current = &nodes[(parent - 1) as usize];
                ensure!(
                    current.file.is_none(),
                    "archive file used as parent directory"
                );
                if let Some(&existing) = current.children.get(OsStr::new(name)) {
                    ensure!(!final_entry, "duplicate path or path type conflict");
                    parent = existing;
                    continue;
                }
                let child = nodes.len() as u64 + 1;
                nodes[(parent - 1) as usize]
                    .children
                    .insert(name.into(), child);
                nodes.push(Node {
                    file: final_entry.then_some(item),
                    bytes: if final_entry { size as u64 } else { 0 },
                    parent,
                    children: BTreeMap::new(),
                    metadata: None,
                });
                paths.insert(full.clone(), (child, final_entry));
                parent = child;
            }
        }
        let dirs = paths
            .values()
            .filter(|(_, file)| !*file)
            .map(|(ino, _)| *ino);
        let files = paths
            .values()
            .filter(|(_, file)| *file)
            .map(|(ino, _)| *ino);
        ensure!(
            dirs.clone().count() == sidecar.directories.len()
                && files.clone().count() == sidecar.files.len(),
            "sidecar node counts do not match archive"
        );
        for (ino, attr) in dirs
            .zip(sidecar.directories)
            .chain(files.zip(sidecar.files))
        {
            nodes[(ino - 1) as usize].metadata = Some(attr);
        }
        Ok(Self {
            archive,
            nodes,
            counters,
            uid: unsafe { libc::getuid() },
            gid: unsafe { libc::getgid() },
            no_open,
        })
    }

    fn node(&self, ino: u64) -> Option<&Node> {
        self.nodes.get(usize::try_from(ino.checked_sub(1)?).ok()?)
    }

    fn attr(&self, ino: u64) -> Option<FileAttr> {
        let node = self.node(ino)?;
        let kind = if node.file.is_some() {
            FileType::RegularFile
        } else {
            FileType::Directory
        };
        Some(FileAttr {
            ino,
            size: node.bytes,
            blocks: node.bytes.div_ceil(512),
            atime: SystemTime::UNIX_EPOCH,
            mtime: node
                .metadata
                .map_or(SystemTime::UNIX_EPOCH, |meta| meta.mtime),
            ctime: SystemTime::UNIX_EPOCH,
            crtime: SystemTime::UNIX_EPOCH,
            kind,
            perm: node.metadata.map_or(0o755, |meta| meta.mode),
            nlink: if node.file.is_some() { 1 } else { 2 },
            uid: self.uid,
            gid: self.gid,
            rdev: 0,
            blksize: 4096,
            flags: 0,
        })
    }
}

impl Filesystem for Mount {
    fn init(&mut self, _req: &Request<'_>, config: &mut fuser::KernelConfig) -> Result<(), i32> {
        if self.no_open {
            config
                .add_capabilities(fuser::consts::FUSE_NO_OPEN_SUPPORT)
                .map_err(|_| libc::EOPNOTSUPP)?;
        }
        Ok(())
    }

    fn lookup(&mut self, _req: &Request<'_>, parent: u64, name: &OsStr, reply: ReplyEntry) {
        let Some(node) = self.node(parent) else {
            return reply.error(libc::ENOENT);
        };
        if node.file.is_some() {
            return reply.error(libc::ENOTDIR);
        }
        match node.children.get(name).and_then(|&ino| self.attr(ino)) {
            Some(attr) => reply.entry(&TTL, &attr, 0),
            None => reply.error(libc::ENOENT),
        }
    }

    fn getattr(&mut self, _req: &Request<'_>, ino: u64, _fh: Option<u64>, reply: ReplyAttr) {
        match self.attr(ino) {
            Some(attr) => reply.attr(&TTL, &attr),
            None => reply.error(libc::ENOENT),
        }
    }

    fn readdir(
        &mut self,
        _req: &Request<'_>,
        ino: u64,
        _fh: u64,
        offset: i64,
        mut reply: ReplyDirectory,
    ) {
        let Some(node) = self.node(ino) else {
            return reply.error(libc::ENOENT);
        };
        if node.file.is_some() {
            return reply.error(libc::ENOTDIR);
        }
        let Ok(offset) = usize::try_from(offset) else {
            return reply.error(libc::EINVAL);
        };
        let lead = [(OsStr::new("."), ino), (OsStr::new(".."), node.parent)];
        let entries = lead
            .into_iter()
            .chain(node.children.iter().map(|(s, &id)| (s.as_os_str(), id)));
        for (index, (name, id)) in entries.enumerate().skip(offset) {
            if reply.add(id, (index + 1) as i64, self.attr(id).unwrap().kind, name) {
                break;
            }
        }
        reply.ok();
    }

    fn open(&mut self, _req: &Request<'_>, ino: u64, flags: i32, reply: ReplyOpen) {
        let Some(node) = self.node(ino) else {
            return reply.error(libc::ENOENT);
        };
        if node.file.is_none() {
            return reply.error(libc::EISDIR);
        }
        if flags & libc::O_ACCMODE != libc::O_RDONLY {
            return reply.error(libc::EROFS);
        }
        self.counters.opens.fetch_add(1, Ordering::Relaxed);
        if self.no_open {
            // Read dispatch uses the immutable inode and never needs a handle.
            // Linux keeps the page cache and stops asking FUSE for OPEN.
            reply.error(libc::ENOSYS);
        } else {
            reply.opened(ino, fuser::consts::FOPEN_KEEP_CACHE);
        }
    }

    fn read(
        &mut self,
        _req: &Request<'_>,
        ino: u64,
        _fh: u64,
        offset: i64,
        size: u32,
        _flags: i32,
        _lock_owner: Option<u64>,
        reply: ReplyData,
    ) {
        let Some(node) = self.node(ino) else {
            return reply.error(libc::ENOENT);
        };
        let Some(item) = node.file else {
            return reply.error(libc::EISDIR);
        };
        let Ok(offset) = usize::try_from(offset) else {
            return reply.error(libc::EINVAL);
        };
        let count = (node.bytes as usize)
            .saturating_sub(offset)
            .min(size as usize);
        if count == 0 {
            return reply.data(&[]);
        }
        self.counters.reads.fetch_add(1, Ordering::Relaxed);
        match self.archive.read(item, offset, count) {
            Ok(bytes) => {
                self.counters
                    .bytes
                    .fetch_add(bytes.len() as u64, Ordering::Relaxed);
                reply.data(&bytes);
            }
            Err(error) => {
                eprintln!("archive decode failure at inode {ino}: {error:#}");
                self.counters.decode_errors.fetch_add(1, Ordering::Relaxed);
                reply.error(libc::EIO);
            }
        }
    }
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().collect();
    let no_open = args.get(5).is_some_and(|arg| arg == "--no-open");
    ensure!(
        args.len() == 5 || (args.len() == 6 && no_open),
        "usage: anton-metadata-mount ARCHIVE EMPTY_MOUNT TELEMETRY_SOCKET SIDECAR [--no-open]"
    );
    let archive = reader::Reader::open(Path::new(&args[1]))?;
    let sidecar = metadata::Sidecar::open(Path::new(&args[4]))?;
    archive.verify_sidecar(&sidecar)?;
    let mount = Path::new(&args[2]);
    ensure!(
        mount.is_dir() && mount.read_dir()?.next().is_none(),
        "mountpoint must be empty"
    );
    let counters = Arc::new(Counters::default());
    let filesystem = Mount::new(archive, sidecar, counters.clone(), no_open)?;
    telemetry(Path::new(&args[3]), counters)?;
    fuser::mount2(
        filesystem,
        mount,
        &[
            MountOption::RO,
            MountOption::NoAtime,
            MountOption::NoDev,
            MountOption::NoExec,
            MountOption::NoSuid,
            MountOption::DefaultPermissions,
            MountOption::FSName("anton-delta".into()),
            MountOption::Subtype("anton-delta".into()),
        ],
    )
    .context("mount private archive")
}
