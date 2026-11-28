// Private, pinned macOS T3 cache experiment.
mod resource_fork;
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    env,
    error::Error,
    ffi::{c_char, c_int, c_uint, c_ulong, c_void, OsStr, OsString},
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    os::{
        fd::AsRawFd,
        macos::fs::MetadataExt as MacMetadataExt,
        unix::{
            ffi::OsStrExt,
            fs::{OpenOptionsExt, PermissionsExt},
        },
    },
    path::{Component, Path, PathBuf},
    process::{Command, Stdio},
};

type Result<T> = std::result::Result<T, Box<dyn Error>>;
type Oid = [u8; 20];
type Counts = BTreeMap<&'static str, u64>;

const TREE: &str = "dc2bc7102cf41b0ebacbc8b0534d7baac7060d09";
const GIT: &str = "/opt/homebrew/bin/git";
const INDEX_HEADER: usize = 1032;
const CHECKSUM_SIZE: usize = 20;
const MAX_INLINE: usize = 3802;
const MAX_LOGICAL: usize = 64 << 10;
const MAX_PACK: u64 = 64 << 20;
const NO_FOLLOW: c_int = 0x100;
const COMPRESSED: u32 = 0x20;

#[link(name = "z")]
unsafe extern "C" {
    fn crc32(crc: c_ulong, data: *const u8, length: c_uint) -> c_ulong;
    fn uncompress2(
        output: *mut u8,
        output_len: *mut c_ulong,
        input: *const u8,
        input_len: *mut c_ulong,
    ) -> c_int;
}

unsafe extern "C" {
    fn CC_SHA1(data: *const c_void, length: c_uint, out: *mut u8) -> *mut u8;
    fn CC_SHA256(data: *const c_void, length: c_uint, out: *mut u8) -> *mut u8;
    fn fsetxattr(
        fd: c_int,
        name: *const c_char,
        value: *const c_void,
        size: usize,
        position: u32,
        options: c_int,
    ) -> c_int;
    fn fchflags(fd: c_int, flags: c_uint) -> c_int;
}

fn require(condition: bool, message: &'static str) -> Result<()> {
    if condition {
        Ok(())
    } else {
        Err(io::Error::new(io::ErrorKind::InvalidData, message).into())
    }
}

fn sha1(data: &[u8]) -> Oid {
    let mut hash = [0; 20];
    unsafe {
        CC_SHA1(
            data.as_ptr().cast(),
            data.len() as c_uint,
            hash.as_mut_ptr(),
        )
    };
    hash
}

fn sha256(data: &[u8]) -> [u8; 32] {
    let mut hash = [0; 32];
    unsafe {
        CC_SHA256(
            data.as_ptr().cast(),
            data.len() as c_uint,
            hash.as_mut_ptr(),
        )
    };
    hash
}

fn be32(data: &[u8], index: usize) -> usize {
    u32::from_be_bytes(data[index..index + 4].try_into().unwrap()) as usize
}

struct Entry {
    path: PathBuf,
    oid: Oid,
    mode: Option<u32>,
}

impl Entry {
    fn parse(row: &[u8]) -> Result<Self> {
        let split = row
            .iter()
            .position(|byte| *byte == b'\t')
            .ok_or("invalid index entry")?;
        let (meta, separator_and_name) = row.split_at(split);
        let name = &separator_and_name[1..];
        let path = Path::new(OsStr::from_bytes(name));
        require(
            !path.as_os_str().is_empty()
                && path.components().all(
                    |component| matches!(component, Component::Normal(name) if name != ".git"),
                ),
            "unsafe path in pinned fixture index",
        )?;
        let mut fields = meta.split(|byte| *byte == b' ');
        let mode = match fields.next() {
            Some(b"100644") => Some(0o644),
            Some(b"100755") => Some(0o755),
            Some(b"120000") => None,
            _ => return Err("unexpected mode in pinned fixture index".into()),
        };
        let hex = fields.next().ok_or("missing Git object id")?;
        require(
            hex.len() == 40 && fields.next() == Some(b"0") && fields.next().is_none(),
            "invalid or unmerged entry in pinned fixture index",
        )?;
        let hex = std::str::from_utf8(hex)?;
        require(hex.is_ascii(), "invalid Git object id")?;
        let mut oid = [0; 20];
        for (index, byte) in oid.iter_mut().enumerate() {
            *byte = u8::from_str_radix(&hex[2 * index..2 * index + 2], 16)?;
        }
        Ok(Self {
            path: path.to_owned(),
            oid,
            mode,
        })
    }

    fn inline_mode(&self) -> Option<u32> {
        self.mode
            .filter(|_| self.path.extension() == Some(OsStr::new("ts")))
    }
}

#[derive(Clone, Copy)]
enum Encoding {
    Inline,
    ResourceFork,
}

struct Stream {
    encoding: Encoding,
    logical: usize,
    zlib: Vec<u8>,
    checksum: [u8; 32],
}

fn packed_blob(
    entry: &[u8],
    oid: &Oid,
    crc: usize,
    allow_fork: bool,
) -> Result<std::result::Result<Stream, &'static str>> {
    let mut head = entry[0];
    match head >> 4 & 7 {
        6 | 7 => return Ok(Err("delta")),
        3 => {}
        _ => return Err("tracked file does not refer to a packed blob".into()),
    }
    let mut logical = usize::from(head & 15);
    let mut next = 1;
    let mut shift = 4;
    while head & 128 != 0 {
        require(shift < usize::BITS - 7, "oversized object header")?;
        head = *entry.get(next).ok_or("truncated packed object header")?;
        logical |= usize::from(head & 127) << shift;
        shift += 7;
        next += 1;
    }
    let stream = &entry[next..];
    let (encoding, overhead) = if stream.len() + 16 <= MAX_INLINE {
        (Encoding::Inline, 16)
    } else if allow_fork {
        (Encoding::ResourceFork, 16 + resource_fork::EXTRA_BYTES)
    } else {
        return Ok(Err("large_xattr"));
    };
    if logical > MAX_LOGICAL {
        return Ok(Err("large_file"));
    }
    if stream.len() + overhead >= logical {
        return Ok(Err("insufficient_saving"));
    }
    require(
        unsafe { crc32(0, entry.as_ptr(), entry.len() as c_uint) } as usize == crc,
        "packed object CRC mismatch",
    )?;
    let mut data = vec![0; logical];
    let mut input_len = stream.len() as c_ulong;
    let mut output_len = logical as c_ulong;
    let result = unsafe {
        uncompress2(
            data.as_mut_ptr(),
            &mut output_len,
            stream.as_ptr(),
            &mut input_len,
        )
    };
    require(
        result == 0 && input_len as usize == stream.len() && output_len as usize == logical,
        "packed stream is incomplete or has trailing bytes",
    )?;
    let mut object = format!("blob {logical}\0").into_bytes();
    object.extend_from_slice(&data);
    require(sha1(&object) == *oid, "packed Git blob hash mismatch")?;
    Ok(Ok(Stream {
        encoding,
        logical,
        zlib: stream.to_vec(),
        checksum: sha256(&data),
    }))
}

#[derive(Default)]
struct Packs {
    streams: HashMap<Oid, Stream>,
    reasons: HashMap<Oid, &'static str>,
    count: u64,
}

impl Packs {
    fn read(directory: &Path, wanted: &HashSet<Oid>, allow_fork: bool) -> Result<Self> {
        let mut files = fs::read_dir(directory)?.collect::<io::Result<Vec<_>>>()?;
        files.sort_by_key(|entry| entry.file_name());
        let mut selected = Self::default();
        for entry in files {
            let index = entry.path();
            let pack_file = index.with_extension("pack");
            if index.extension() != Some(OsStr::new("idx")) || !entry.file_type()?.is_file() {
                continue;
            }
            let Some(meta) = fs::symlink_metadata(&pack_file).ok() else {
                continue;
            };
            if !meta.is_file()
                || !(32..=MAX_PACK).contains(&meta.len())
                || entry.metadata()?.len() > MAX_PACK
            {
                continue;
            }
            let idx = fs::read(index)?;
            if idx.len() < INDEX_HEADER + 2 * CHECKSUM_SIZE
                || !idx.starts_with(b"\xfftOc\0\0\0\x02")
            {
                continue;
            }
            let n = be32(&idx, 1028);
            if n == 0 || idx.len() != INDEX_HEADER + 2 * CHECKSUM_SIZE + 28 * n {
                continue; // Includes indexes with 64-bit offsets.
            }
            let pack = fs::read(pack_file)?;
            require(
                (32..=MAX_PACK as usize).contains(&pack.len()),
                "Git pack changed size during read",
            )?;
            let end = pack.len() - CHECKSUM_SIZE;
            let tail = idx.len() - CHECKSUM_SIZE;
            require(
                pack.starts_with(b"PACK") && be32(&pack, 4) == 2 && be32(&pack, 8) == n,
                "Git pack version or object count mismatch",
            )?;
            require(
                sha1(&pack[..end]) == pack[end..]
                    && sha1(&idx[..tail]) == idx[tail..]
                    && idx[tail - CHECKSUM_SIZE..tail] == pack[end..],
                "Git pack or index checksum mismatch",
            )?;
            let crc_start = INDEX_HEADER + 20 * n;
            let offsets_start = crc_start + 4 * n;
            let mut offsets: Vec<_> = (0..n)
                .map(|i| (be32(&idx, offsets_start + 4 * i), i))
                .collect();
            offsets.sort_unstable();
            require(
                offsets[0].0 == 12
                    && offsets[n - 1].0 < end
                    && offsets.windows(2).all(|pair| pair[0].0 < pair[1].0),
                "invalid packed object boundary",
            )?;
            selected.count += 1;
            for (position, (offset, index)) in offsets.iter().copied().enumerate() {
                let oid_start = INDEX_HEADER + 20 * index;
                let oid: Oid = idx[oid_start..oid_start + 20].try_into().unwrap();
                if !wanted.contains(&oid) || selected.streams.contains_key(&oid) {
                    continue;
                }
                let next = offsets.get(position + 1).map_or(end, |(next, _)| *next);
                let crc = be32(&idx, crc_start + 4 * index);
                match packed_blob(&pack[offset..next], &oid, crc, allow_fork)? {
                    Ok(stream) => {
                        selected.streams.insert(oid, stream);
                    }
                    Err(reason) => {
                        selected.reasons.insert(oid, reason);
                    }
                }
            }
        }
        Ok(selected)
    }
}

struct Stage {
    source_objects: PathBuf,
    files: PathBuf,
    prefix: Vec<OsString>,
}

impl Stage {
    fn authorize(
        cache: PathBuf,
        files: PathBuf,
        tree: OsString,
        prefix: Vec<OsString>,
    ) -> Result<Self> {
        let index = PathBuf::from(env::var_os("GIT_INDEX_FILE").ok_or("missing private index")?);
        let staging = index.parent().ok_or("missing private staging directory")?;
        let worktree = format!(
            "--work-tree={}",
            files.to_str().ok_or("invalid private output path")?
        );
        require(
            tree == TREE
                && cache.ends_with("profile/caches/worktree-checkouts")
                && index.file_name() == Some(OsStr::new("index"))
                && staging
                    .file_name()
                    .and_then(OsStr::to_str)
                    .is_some_and(|name| name.starts_with(".staging-"))
                && staging.parent().and_then(Path::parent) == Some(cache.as_path())
                && staging.join("files") == files
                && files.canonicalize()? == files
                && cache.canonicalize()? == cache
                && prefix.iter().any(|argument| argument == worktree.as_str())
                && fs::read_dir(&files)?.next().is_none(),
            "expected a fresh pinned T3 cache stage",
        )?;
        let source_objects = cache
            .ancestors()
            .nth(3)
            .ok_or("missing disposable image root")?
            .join("fixture/.git/objects");
        Ok(Self {
            source_objects,
            files,
            prefix,
        })
    }

    fn git(&self, args: &[&str]) -> Command {
        let mut command = Command::new(GIT);
        command
            .args(&self.prefix)
            .args(args)
            .env("GIT_NO_LAZY_FETCH", "1")
            .env("GIT_ALLOW_PROTOCOL", "");
        command
    }

    fn output(&self, args: &[&str]) -> Result<Vec<u8>> {
        let output = self.git(args).output()?;
        require(output.status.success(), "native Git operation failed")?;
        Ok(output.stdout)
    }

    fn native_checkout(&self, fallback: &[u8]) -> Result<()> {
        if fallback.is_empty() {
            return Ok(());
        }
        let mut child = self
            .git(&["checkout-index", "--stdin", "-z"])
            .stdin(Stdio::piped())
            .spawn()?;
        let written = child
            .stdin
            .take()
            .ok_or("checkout-index stdin missing")?
            .write_all(fallback);
        let status = child.wait()?;
        written?;
        require(status.success(), "native subset checkout failed")
    }

    fn run(&self, allow_fork: bool) -> Result<Counts> {
        self.output(&["read-tree", "--reset", TREE])?;
        let index = self.output(&["ls-files", "--stage", "-z"])?;
        let records = index
            .strip_suffix(b"\0")
            .ok_or("unterminated ls-files response")?;
        let entries: Vec<_> = records
            .split(|byte| *byte == 0)
            .map(Entry::parse)
            .collect::<Result<_>>()?;
        require(
            entries.len() == 1617,
            "pinned fixture index entry count changed",
        )?;
        let wanted = entries
            .iter()
            .filter(|entry| entry.inline_mode().is_some())
            .map(|entry| entry.oid)
            .collect();
        let location = self.output(&[
            "rev-parse",
            "--path-format=absolute",
            "--git-path",
            "objects",
        ])?;
        let location = location
            .strip_suffix(b"\n")
            .ok_or("unterminated objects path")?;
        let objects = Path::new(OsStr::from_bytes(location));
        require(
            objects == self.source_objects && objects.canonicalize()? == objects,
            "objects must belong to the disposable T3 source clone",
        )?;
        let pack_dir = objects.join("pack");
        let packs = Packs::read(&pack_dir, &wanted, allow_fork)?;
        let mut stats = Counts::from([
            ("packs", packs.count),
            ("tracked_paths", entries.len() as u64),
        ]);
        let mut fallback = Vec::new();
        let mut prepared_dirs = HashSet::new();
        for entry in entries {
            if let (Some(mode), Some(stream)) = (entry.inline_mode(), packs.streams.get(&entry.oid))
            {
                let parent = entry.path.parent().ok_or("missing output parent")?;
                if prepared_dirs.insert(parent.to_owned()) {
                    fs::create_dir_all(self.files.join(parent))?;
                }
                put_compressed(&self.files.join(&entry.path), mode, stream)?;
                *stats.entry("reused_paths").or_default() += 1;
                let (paths, bytes) = match stream.encoding {
                    Encoding::Inline => ("inline_paths", "inline_zlib_bytes"),
                    Encoding::ResourceFork => ("resource_paths", "resource_zlib_bytes"),
                };
                *stats.entry(paths).or_default() += 1;
                *stats.entry(bytes).or_default() += stream.zlib.len() as u64;
                *stats.entry("executable_reused").or_default() += u64::from(mode == 0o755);
                *stats.entry("logical_bytes_reused").or_default() += stream.logical as u64;
            } else {
                let reason = if entry.inline_mode().is_some() {
                    packs
                        .reasons
                        .get(&entry.oid)
                        .copied()
                        .unwrap_or("no_usable_pack")
                } else {
                    "native_control"
                };
                *stats.entry(reason).or_default() += 1;
                *stats.entry("native_paths").or_default() += 1;
                fallback.extend_from_slice(entry.path.as_os_str().as_bytes());
                fallback.push(0);
            }
        }
        self.native_checkout(&fallback)?;
        require(
            stats.get("reused_paths").copied().unwrap_or(0) > 0
                && stats.get("native_paths").copied().unwrap_or(0) > 0
                && stats["native_paths"] + stats["reused_paths"] == stats["tracked_paths"],
            "hybrid did not exercise both materialization paths",
        )?;
        Ok(stats)
    }
}

fn set_xattr(file: &File, name: &std::ffi::CStr, data: &[u8], options: c_int) -> Result<()> {
    if unsafe {
        fsetxattr(
            file.as_raw_fd(),
            name.as_ptr(),
            data.as_ptr().cast(),
            data.len(),
            0,
            options,
        )
    } != 0
    {
        return Err(io::Error::last_os_error().into());
    }
    Ok(())
}

fn put_compressed(path: &Path, mode: u32, stream: &Stream) -> Result<()> {
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create_new(true)
        .mode(mode)
        .custom_flags(NO_FOLLOW)
        .open(path)?;
    let kind: u32 = match stream.encoding {
        Encoding::Inline => 3,
        Encoding::ResourceFork => {
            let fork = resource_fork::resource_fork(&stream.zlib)?;
            set_xattr(&file, c"com.apple.ResourceFork", &fork, 0x02)?;
            4
        }
    };
    let mut header = Vec::with_capacity(16 + if kind == 3 { stream.zlib.len() } else { 0 });
    header.extend_from_slice(&0x636d_7066_u32.to_le_bytes());
    header.extend_from_slice(&kind.to_le_bytes());
    header.extend_from_slice(&(stream.logical as u64).to_le_bytes());
    if kind == 3 {
        header.extend_from_slice(&stream.zlib);
    }
    set_xattr(&file, c"com.apple.decmpfs", &header, 0x22)?;
    if unsafe { fchflags(file.as_raw_fd(), COMPRESSED) } != 0 {
        return Err(io::Error::last_os_error().into());
    }
    drop(file); // Reopen to verify transparent filesystem reads.
    let file = File::open(path)?;
    let metadata = file.metadata()?;
    require(
        metadata.is_file()
            && metadata.permissions().mode() & 0o777 == mode
            && metadata.st_flags() & COMPRESSED != 0
            && metadata.len() == stream.logical as u64,
        "native compressed file metadata differs",
    )?;
    let mut data = Vec::with_capacity(stream.logical);
    file.take(stream.logical as u64 + 1)
        .read_to_end(&mut data)?;
    require(
        data.len() == stream.logical && sha256(&data) == stream.checksum,
        "native compressed file readback differs",
    )?;
    Ok(())
}

fn main() -> Result<()> {
    let mut args = env::args_os().skip(1);
    let cache = PathBuf::from(args.next().ok_or("missing private cache path")?);
    let files = PathBuf::from(args.next().ok_or("missing private files path")?);
    let tree = args.next().ok_or("missing fixture tree")?;
    let allowed = args.next().ok_or("missing compression mode")?;
    require(
        allowed == "inline" || allowed == "resource",
        "unsupported compression mode",
    )?;
    let stage = Stage::authorize(cache, files, tree, args.collect())?;
    let stats = stage.run(allowed == "resource")?;
    let mut fields = stats.iter();
    if let Some((key, value)) = fields.next() {
        print!("{{\"{key}\":{value}");
        for (key, value) in fields {
            print!(",\"{key}\":{value}");
        }
        println!("}}");
    }
    Ok(())
}
