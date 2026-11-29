mod block_cache;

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

    use super::{
        block_cache::{Block, BlockCache},
        Arc, Counters, Ordering,
    };

    pub(super) struct Reader {
        archive: Archive,
        cache: BlockCache,
        counters: Arc<Counters>,
    }

    impl Reader {
        pub(super) fn open(path: &Path, capacity: usize, counters: Arc<Counters>) -> Result<Self> {
            Ok(Self {
                archive: Archive::open(path)?,
                cache: BlockCache::new(capacity),
                counters,
            })
        }

        pub(super) fn entries(&self) -> impl Iterator<Item = (&str, usize)> {
            self.archive
                .index
                .items
                .iter()
                .map(|item| (item.path.as_str(), item.bytes))
        }

        fn block(&mut self, id: u32, donor: bool) -> Result<Block> {
            if let Some(data) = self.cache.get(id) {
                self.counters.block_hits.fetch_add(1, Ordering::Relaxed);
                if donor {
                    self.counters.donor_hits.fetch_add(1, Ordering::Relaxed);
                }
                return Ok(data);
            }
            self.counters.block_misses.fetch_add(1, Ordering::Relaxed);
            if donor {
                self.counters.donor_misses.fetch_add(1, Ordering::Relaxed);
            }
            let chunk = &self.archive.index.chunks[id as usize];
            let (raw, base) = (chunk.raw as usize, chunk.base);
            let stored = self.archive.stored_bytes(id)?;
            self.counters
                .stored_bytes
                .fetch_add(stored.len() as u64, Ordering::Relaxed);
            let data = if stored.len() == raw {
                stored
            } else {
                if let Some(base) = base {
                    let donor = self.block(base, true)?;
                    self.archive.delta_codec.set_dictionary(donor.as_slice())?;
                }
                self.counters.decoder_calls.fetch_add(1, Ordering::Relaxed);
                self.counters
                    .decoded_bytes
                    .fetch_add(raw as u64, Ordering::Relaxed);
                if base.is_some() {
                    self.archive.delta_codec.decompress(&stored, raw)?
                } else {
                    self.archive.codec.decompress(&stored, raw)?
                }
            };
            ensure!(data.len() == raw, "decoded block length mismatch");
            let data = Arc::new(data);
            let evictions = self.cache.insert(id, &data);
            let (charge, payload) = self.cache.usage();
            self.counters
                .evictions
                .fetch_add(evictions, Ordering::Relaxed);
            self.counters.cache_charge.store(charge, Ordering::Relaxed);
            self.counters
                .cache_payload
                .store(payload, Ordering::Relaxed);
            self.counters
                .peak_charge
                .fetch_max(charge, Ordering::Relaxed);
            Ok(data)
        }

        pub(super) fn read(&mut self, item: usize, offset: usize, size: usize) -> Result<Vec<u8>> {
            let item = &self.archive.index.items[item];
            ensure!(offset <= item.bytes && size <= item.bytes - offset);
            let recipe = item.recipe as usize;
            let mut block = self.archive.starts[recipe].partition_point(|p| *p <= offset) - 1;
            let mut out = Vec::with_capacity(size);
            while out.len() < size {
                let id = self.archive.index.recipes[recipe][block];
                let from = (offset + out.len()) - self.archive.starts[recipe][block];
                let plain = self.block(id, false)?;
                let count = (size - out.len()).min(plain.len() - from);
                out.extend_from_slice(&plain[from..from + count]);
                block += 1;
            }
            Ok(out)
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
    decoder_calls: AtomicU64,
    decoded_bytes: AtomicU64,
    stored_bytes: AtomicU64,
    block_hits: AtomicU64,
    block_misses: AtomicU64,
    donor_hits: AtomicU64,
    donor_misses: AtomicU64,
    cache_charge: AtomicU64,
    cache_payload: AtomicU64,
    peak_charge: AtomicU64,
    evictions: AtomicU64,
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
                "decoder_calls": counters.decoder_calls.load(Ordering::Relaxed),
                "decoded_bytes": counters.decoded_bytes.load(Ordering::Relaxed),
                "stored_bytes": counters.stored_bytes.load(Ordering::Relaxed),
                "block_hits": counters.block_hits.load(Ordering::Relaxed),
                "block_misses": counters.block_misses.load(Ordering::Relaxed),
                "donor_hits": counters.donor_hits.load(Ordering::Relaxed),
                "donor_misses": counters.donor_misses.load(Ordering::Relaxed),
                "cache_charge": counters.cache_charge.load(Ordering::Relaxed),
                "cache_payload": counters.cache_payload.load(Ordering::Relaxed),
                "peak_charge": counters.peak_charge.load(Ordering::Relaxed),
                "evictions": counters.evictions.load(Ordering::Relaxed),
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
}

struct Mount {
    archive: reader::Reader,
    nodes: Vec<Node>,
    counters: Arc<Counters>,
    uid: u32,
    gid: u32,
    no_open: bool,
    direct: bool,
}

impl Mount {
    fn new(
        archive: reader::Reader,
        counters: Arc<Counters>,
        no_open: bool,
        direct: bool,
    ) -> Result<Self> {
        let mut nodes = vec![Node {
            file: None,
            bytes: 0,
            parent: 1,
            children: BTreeMap::new(),
        }];
        for (item, (path, size)) in archive.entries().enumerate() {
            let mut parent: u64 = 1;
            let mut parts = path.split('/').peekable();
            while let Some(name) = parts.next() {
                ensure!(
                    !name.is_empty()
                        && name != "."
                        && name != ".."
                        && name.len() <= 255
                        && !name.contains('\0'),
                    "unsafe archive path"
                );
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
                });
                parent = child;
            }
        }
        Ok(Self {
            archive,
            nodes,
            counters,
            uid: unsafe { libc::getuid() },
            gid: unsafe { libc::getgid() },
            no_open,
            direct,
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
            mtime: SystemTime::UNIX_EPOCH,
            ctime: SystemTime::UNIX_EPOCH,
            crtime: SystemTime::UNIX_EPOCH,
            kind,
            perm: if node.file.is_some() { 0o644 } else { 0o755 },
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
        } else if self.direct {
            reply.opened(ino, fuser::consts::FOPEN_DIRECT_IO);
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
    ensure!(args.len() >= 4,
        "usage: anton-chunk-mount ARCHIVE EMPTY_MOUNT TELEMETRY_SOCKET [--no-open|--direct] [--cache-mib N]");
    let mut no_open = false;
    let mut direct = false;
    let mut cap = 0;
    let mut options = args[4..].iter();
    while let Some(arg) = options.next() {
        match arg.to_str() {
            Some("--no-open") => no_open = true,
            Some("--direct") => direct = true,
            Some("--cache-mib") => {
                let mib: usize = options
                    .next()
                    .and_then(|v| v.to_str())
                    .context("cache size required")?
                    .parse()?;
                ensure!(mib <= 32, "cache size exceeds 32 MiB");
                cap = mib << 20;
            }
            _ => anyhow::bail!("unknown mount option"),
        }
    }
    ensure!(!(no_open && direct), "direct I/O requires open replies");
    let counters = Arc::new(Counters::default());
    let archive = reader::Reader::open(Path::new(&args[1]), cap, counters.clone())?;
    let mount = Path::new(&args[2]);
    ensure!(
        mount.is_dir() && mount.read_dir()?.next().is_none(),
        "mountpoint must be empty"
    );
    let filesystem = Mount::new(archive, counters.clone(), no_open, direct)?;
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
