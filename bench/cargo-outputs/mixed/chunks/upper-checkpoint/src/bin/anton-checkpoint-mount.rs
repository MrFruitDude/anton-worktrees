use anyhow::{ensure, Context, Result};
use fuser::{
    FileAttr, FileType, Filesystem, MountOption, ReplyAttr, ReplyData, ReplyDirectory, ReplyEntry,
    ReplyOpen, ReplyXattr, Request,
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
#[path = "../main.rs"]
mod checkpoint;
use checkpoint::{managed_close::Reopen, metadata, DecodeStats, ReadView};

const TTL: Duration = Duration::from_secs(300);

#[derive(Default)]
struct Counters {
    opens: AtomicU64,
    reads: AtomicU64,
    bytes: AtomicU64,
    decode_errors: AtomicU64,
}

fn telemetry(
    path: &Path,
    counters: Arc<Counters>,
    decoder: Option<Arc<DecodeStats>>,
) -> Result<()> {
    let listener = UnixListener::bind(path)?;
    std::thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { break };
            let mut stats = json!({
                "opens": counters.opens.load(Ordering::Relaxed),
                "reads": counters.reads.load(Ordering::Relaxed),
                "bytes": counters.bytes.load(Ordering::Relaxed),
                "decode_errors": counters.decode_errors.load(Ordering::Relaxed),
            });
            if let Some(decoder) = &decoder {
                stats["cache_hits"] = decoder.hits.load(Ordering::Relaxed).into();
                stats["cross_item_hits"] = decoder.cross_item_hits.load(Ordering::Relaxed).into();
                stats["block_loads"] = decoder.block_loads.load(Ordering::Relaxed).into();
                stats["zstd_decodes"] = decoder.zstd_decodes.load(Ordering::Relaxed).into();
                stats["archive_stored_bytes"] =
                    decoder.archive_stored_bytes.load(Ordering::Relaxed).into();
                stats["cache_evictions"] = decoder.evictions.load(Ordering::Relaxed).into();
                stats["cache_charge"] = decoder.cache_charge.load(Ordering::Relaxed).into();
                stats["cache_high_water"] = decoder.cache_high_water.load(Ordering::Relaxed).into();
                stats["cache_entries"] = decoder.cache_entries.load(Ordering::Relaxed).into();
            }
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
    archive: ReadView,
    nodes: Vec<Node>,
    counters: Arc<Counters>,
    uid: u32,
    gid: u32,
    no_open: bool,
}

impl Mount {
    fn new(
        archive: ReadView,
        counters: Arc<Counters>,
        no_open: bool,
        base_metadata: Option<metadata::Sidecar>,
    ) -> Result<Self> {
        if let Some(sidecar) = &base_metadata {
            sidecar.verify_digest(&archive.base_digest)?;
            archive.require_edit_metadata()?;
        }
        let mut sorted_paths = base_metadata.as_ref().map(|_| BTreeMap::new());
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
            let mut prefix_end = 0;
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
                prefix_end += name.len() + 1;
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
                if let Some(paths) = &mut sorted_paths {
                    paths.insert(&path[..prefix_end - 1], nodes.len());
                }
                nodes[(parent - 1) as usize]
                    .children
                    .insert(name.into(), child);
                nodes.push(Node {
                    file: final_entry.then_some(item),
                    bytes: if final_entry { size as u64 } else { 0 },
                    parent,
                    children: BTreeMap::new(),
                    metadata: if final_entry {
                        archive.metadata(item).map(|edit| metadata::Metadata {
                            mode: edit.mode,
                            mtime: edit.mtime(),
                        })
                    } else {
                        None
                    },
                });
                parent = child;
            }
        }
        if let (Some(paths), Some(sidecar)) = (sorted_paths, base_metadata) {
            let mut directories = sidecar.directories.into_iter();
            let mut files = sidecar.files.into_iter();
            for index in paths.into_values() {
                let node = &mut nodes[index];
                let base = if node.file.is_some() {
                    files.next()
                } else {
                    directories.next()
                }
                .context("base metadata has too few entries")?;
                // Consume every base row in full path order. Edited attributes take priority.
                node.metadata.get_or_insert(base);
            }
            ensure!(
                files.next().is_none() && directories.next().is_none(),
                "base metadata has extra entries"
            );
        }
        Ok(Self {
            archive,
            nodes,
            counters,
            uid: unsafe { libc::geteuid() },
            gid: unsafe { libc::getegid() },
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
        let metadata = node.metadata;
        Some(FileAttr {
            ino,
            size: node.bytes,
            blocks: node.bytes.div_ceil(512),
            atime: SystemTime::UNIX_EPOCH,
            mtime: metadata.map_or(SystemTime::UNIX_EPOCH, |value| value.mtime),
            ctime: SystemTime::UNIX_EPOCH,
            crtime: SystemTime::UNIX_EPOCH,
            kind,
            perm: metadata.map_or(if node.file.is_some() { 0o644 } else { 0o755 }, |value| {
                value.mode
            }),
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

    fn listxattr(&mut self, _req: &Request<'_>, ino: u64, size: u32, reply: ReplyXattr) {
        match self.node(ino) {
            None => reply.error(libc::ENOENT),
            Some(node) if node.metadata.is_some() => {
                if size == 0 {
                    reply.size(0);
                } else {
                    reply.data(&[]);
                }
            }
            Some(_) => reply.error(libc::EOPNOTSUPP),
        }
    }

    fn getxattr(
        &mut self,
        _req: &Request<'_>,
        ino: u64,
        _name: &OsStr,
        _size: u32,
        reply: ReplyXattr,
    ) {
        match self.node(ino) {
            None => reply.error(libc::ENOENT),
            Some(node) if node.metadata.is_some() => {
                reply.error(libc::ENODATA);
            }
            Some(_) => reply.error(libc::EOPNOTSUPP),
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
    ensure!(
        args.len() >= 5,
        "usage: anton-checkpoint-mount ARCHIVE CHECKPOINT EMPTY_MOUNT SOCKET [--no-open] [--base-metadata FILE] [--block-cache] [--decode-stats]\n       anton-checkpoint-mount --generation GENERATION EMPTY_MOUNT SOCKET [--no-open] [--block-cache] [--decode-stats] [--verity-fast]"
    );
    let generation_mode = args[1] == "--generation";
    let mut no_open = false;
    let mut verity_fast = false;
    let mut block_cache = false;
    let mut decode_stats = false;
    let mut base_metadata = None;
    let mut flags = args[5..].iter();
    while let Some(flag) = flags.next() {
        if flag == "--no-open" && !no_open {
            no_open = true;
        } else if flag == "--block-cache" && !block_cache {
            block_cache = true;
        } else if flag == "--decode-stats" && !decode_stats {
            decode_stats = true;
        } else if flag == "--verity-fast" && !verity_fast {
            ensure!(generation_mode, "--verity-fast requires --generation");
            verity_fast = true;
        } else if flag == "--base-metadata" && base_metadata.is_none() {
            ensure!(
                !generation_mode,
                "--base-metadata cannot override a generation"
            );
            let path = flags.next().context("--base-metadata requires a file")?;
            base_metadata = Some(Path::new(path));
        } else {
            anyhow::bail!("unknown or repeated option: {}", flag.to_string_lossy());
        }
    }
    let saved = generation_mode
        .then(|| Reopen::load(Path::new(&args[2])))
        .transpose()?;
    // Keep exclusive ownership of the writable layers until the FUSE daemon exits.
    let _lease = saved.as_ref().map(Reopen::lease).transpose()?;
    let archive_path = saved.as_ref().map_or(Path::new(&args[1]), |generation| {
        generation.archive.as_path()
    });
    let checkpoint_path = saved.as_ref().map_or(Path::new(&args[2]), |generation| {
        generation.checkpoint.as_path()
    });
    let base_metadata = saved
        .as_ref()
        .map_or(base_metadata, |generation| {
            generation.base_metadata.as_deref()
        })
        .map(metadata::Sidecar::open)
        .transpose()?;
    let mut archive = if verity_fast {
        let generation = saved.as_ref().context("missing generation")?;
        let (view, used_fast_path) = ReadView::open_with_verity(
            archive_path,
            checkpoint_path,
            &generation.base_sha256,
            generation.verity_proof.as_ref(),
        )?;
        if used_fast_path {
            eprintln!("base verification: fs-verity");
        } else {
            eprintln!("base verification: full SHA-256");
        }
        view
    } else {
        ReadView::open(archive_path, checkpoint_path)?
    };
    if let Some(generation) = &saved {
        ensure!(
            checkpoint::hex(archive.base_digest) == generation.base_sha256,
            "generation base archive digest differs"
        );
    }
    let decoder = archive.configure_block_cache(block_cache, decode_stats);
    let mount = Path::new(&args[3]);
    ensure!(
        mount.is_dir() && mount.read_dir()?.next().is_none(),
        "mountpoint must be empty"
    );
    let counters = Arc::new(Counters::default());
    let filesystem = Mount::new(archive, counters.clone(), no_open, base_metadata)?;
    telemetry(Path::new(&args[4]), counters, decoder)?;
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
            MountOption::FSName("anton-checkpoint".into()),
            MountOption::Subtype("anton-checkpoint".into()),
        ],
    )
    .context("mount private checkpoint view")
}
