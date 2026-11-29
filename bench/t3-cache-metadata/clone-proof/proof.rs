//! macOS experiment for a verified, sealed source and an unpublished destination.
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    env,
    ffi::{c_char, c_int, c_void, CString},
    fs, io,
    os::{
        fd::{AsRawFd, FromRawFd, OwnedFd},
        macos::fs::MetadataExt as DarwinMetadata,
        unix::fs::{MetadataExt, OpenOptionsExt},
    },
    path::Path,
    process::ExitCode,
    time::Instant,
};

const NAME: u32 = 1;
const DEVICE: u32 = 2;
const KIND: u32 = 8;
const MODE: u32 = 0x2_0000;
const FLAGS: u32 = 0x4_0000;
const FIRMLINK: u32 = 0x0080_0000; // SF_FIRMLINK
const IMMUTABLE: u32 = 0x0000_0002; // UF_IMMUTABLE
const GENERATION: u32 = 0x8_0000;
const ERROR: u32 = 0x2000_0000;
const RETURNED: u32 = 0x8000_0000;
const DATA_LENGTH: u32 = 0x200;
const CLONE_ID: u32 = 0x100;
const VOL_UUID: u32 = 0x4_0000;
const VOL_TYPE_NAME: u32 = 0x10_0000;
const VOL_INFO: u32 = 0x8000_0000;
const EXTENDED: u64 = 0x20;
const DIRECTORY: c_int = 0x110_0100; // O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC
const ROOT_DIRECTORY: c_int = 0x110_0000; // O_DIRECTORY | O_CLOEXEC
const NOFOLLOW_ANY: c_int = 0x2000_0000;
const COMMON: u32 = NAME | DEVICE | KIND | MODE | FLAGS | GENERATION | ERROR | RETURNED;

#[repr(C)]
struct AttrList {
    count: u16,
    reserved: u16,
    common: u32,
    volume: u32,
    directory: u32,
    file: u32,
    extended: u32,
}

unsafe extern "C" {
    fn getattrlistbulk(
        fd: c_int,
        attr: *mut AttrList,
        buf: *mut c_void,
        len: usize,
        flags: u64,
    ) -> c_int;
    fn fgetattrlist(
        fd: c_int,
        attr: *mut AttrList,
        buf: *mut c_void,
        len: usize,
        flags: usize,
    ) -> c_int;
    fn openat(fd: c_int, path: *const c_char, flags: c_int, ...) -> c_int;
}

#[derive(Default)]
struct Node<'a> {
    index: Option<usize>,
    children: HashMap<&'a [u8], Node<'a>>,
}

#[derive(Clone, Copy)]
struct Stamp {
    clone_id: u64,
    data_length: u64,
    executable: bool,
}

type Failure = &'static str;
type Entry = Result<Stamp, Failure>;
type Result<T, E = Failure> = std::result::Result<T, E>;

fn word(bytes: &[u8], offset: usize) -> Result<u32> {
    let value = bytes.get(offset..offset + 4).ok_or("malformed record")?;
    Ok(u32::from_ne_bytes(value.try_into().unwrap()))
}

fn quad(bytes: &[u8], offset: usize) -> Result<u64> {
    let value = bytes.get(offset..offset + 8).ok_or("malformed record")?;
    Ok(u64::from_ne_bytes(value.try_into().unwrap()))
}

fn reference(bytes: &[u8], base: usize, fixed_end: usize) -> Result<&[u8]> {
    let offset = usize::try_from(word(bytes, base)? as i32).map_err(|_| "bad name offset")?;
    let start = base.checked_add(offset).ok_or("bad name offset")?;
    let end = start
        .checked_add(word(bytes, base + 4)? as usize)
        .ok_or("bad name size")?;
    if start < fixed_end {
        return Err("bad name offset");
    }
    let value = bytes
        .get(start..end)
        .and_then(|s| s.strip_suffix(&[0]))
        .ok_or("bad name size")?;
    if value.is_empty() || value.contains(&0) || value.contains(&b'/') {
        return Err("bad name");
    }
    Ok(value)
}

#[derive(PartialEq)]
struct Volume(u32, [u8; 16]);

fn volume(root: &fs::File) -> Result<Volume> {
    let mut attrs = AttrList {
        count: 5,
        reserved: 0,
        common: RETURNED,
        volume: VOL_INFO | VOL_UUID | VOL_TYPE_NAME,
        directory: 0,
        file: 0,
        extended: 0,
    };
    let mut bytes = [0; 256];
    let status = unsafe {
        fgetattrlist(
            root.as_raw_fd(),
            &mut attrs,
            bytes.as_mut_ptr().cast(),
            bytes.len(),
            0,
        )
    };
    let bytes = bytes
        .get(..word(&bytes, 0)? as usize)
        .ok_or("volume record invalid")?;
    if status != 0
        || word(bytes, 4)? != RETURNED
        || word(bytes, 8)? & (VOL_UUID | VOL_TYPE_NAME) != VOL_UUID | VOL_TYPE_NAME
    {
        return Err("volume attributes unavailable");
    }
    let uuid: [u8; 16] = bytes
        .get(24..40)
        .ok_or("missing volume UUID")?
        .try_into()
        .unwrap();
    if uuid == [0; 16] || reference(bytes, 40, 48)? != b"apfs" {
        return Err("APFS identity unavailable");
    }
    let dev = root.metadata().map_err(|_| "root stat unavailable")?.dev();
    Ok(Volume(
        u32::try_from(dev).map_err(|_| "root device invalid")?,
        uuid,
    ))
}

fn file_stamp(record: &[u8], common: u32, base: usize, destination: bool) -> Entry {
    // base points just after NAME, DEVID and OBJTYPE. Error, if present, was
    // packed before NAME. Darwin packs attributes in group order on 4-byte boundaries.
    if common & (MODE | FLAGS | GENERATION) != MODE | FLAGS | GENERATION
        || word(record, 8)? != 0
        || word(record, 12)? != 0
        || word(record, 16)? != DATA_LENGTH
        || word(record, 20)? != CLONE_ID
    {
        return Err("file attributes omitted");
    }
    reference(record, base - 16, base + 28)?;
    if !destination && word(record, base + 4)? & IMMUTABLE == 0 {
        return Err("source file not sealed");
    }
    let generation = word(record, base + 8)?;
    if generation == 0 || (destination && generation != 1) {
        return Err(if generation == 0 {
            "generation zero"
        } else {
            "generation changed"
        });
    }
    let clone_id = quad(record, base + 20)?;
    let data_length = quad(record, base + 12)?;
    if clone_id == 0 || data_length == 0 {
        return Err("zero clone ID or size");
    }
    Ok(Stamp {
        clone_id,
        data_length,
        executable: word(record, base)? & 0o100 != 0,
    })
}

fn scan(
    fd: c_int,
    tree: &Node<'_>,
    device: u32,
    buffer: &mut [u8],
    out: &mut [Entry],
    omission: bool,
    destination: bool,
) -> Result<()> {
    let mut attrs = AttrList {
        count: 5,
        reserved: 0,
        common: COMMON,
        volume: 0,
        directory: 0,
        file: DATA_LENGTH,
        extended: if omission { 0 } else { CLONE_ID },
    };
    let mut seen = HashSet::with_capacity(tree.children.len());
    let mut subdirs = Vec::new();
    loop {
        let count = unsafe {
            getattrlistbulk(
                fd,
                &mut attrs,
                buffer.as_mut_ptr().cast(),
                buffer.len(),
                EXTENDED,
            )
        };
        if count < 0 {
            return Err("bulk syscall failed");
        }
        if count == 0 {
            break;
        }
        let mut tail = &buffer[..];
        for _ in 0..count {
            let size = word(tail, 0)? as usize;
            if size < 24 || size % 8 != 0 {
                return Err("bad record size");
            }
            let record = tail.get(..size).ok_or("truncated record")?;
            tail = &tail[size..];
            let common = word(record, 4)?;
            if common & (RETURNED | NAME) != RETURNED | NAME {
                return Err("name metadata omitted");
            }
            let name_pos = if common & ERROR == 0 { 24 } else { 28 };
            let name = reference(record, name_pos, name_pos + 8)?;
            let Some((&key, child)) = tree.children.get_key_value(name) else {
                continue;
            };
            if !seen.insert(key) {
                return Err("duplicate directory entry");
            }
            if common & ERROR != 0 && word(record, 24)? != 0 {
                if let Some(index) = child.index {
                    out[index] = Err("entry attribute error");
                }
                continue;
            }
            if common & (DEVICE | KIND) != DEVICE | KIND {
                if let Some(index) = child.index {
                    out[index] = Err("device or type omitted");
                }
                continue;
            }
            let entry_device = word(record, name_pos + 8)?;
            if entry_device != device {
                if let Some(index) = child.index {
                    out[index] = Err("different file device");
                }
                continue;
            }
            let kind = word(record, name_pos + 12)?;
            if let Some(index) = child.index {
                out[index] = if kind == 1 {
                    file_stamp(record, common, name_pos + 16, destination)
                } else {
                    Err("nonregular path")
                };
            }
            if !child.children.is_empty() && kind == 2 && common & (MODE | FLAGS) == MODE | FLAGS {
                let flags = word(record, name_pos + 20)?;
                if flags & FIRMLINK == 0 && (destination || flags & IMMUTABLE != 0) {
                    subdirs.push((key, child));
                }
            }
        }
    }
    for (name, child) in subdirs {
        let name = CString::new(name).map_err(|_| "bad directory name")?;
        let sub = unsafe { openat(fd, name.as_ptr(), DIRECTORY) };
        if sub < 0 {
            continue;
        }
        let sub = unsafe { OwnedFd::from_raw_fd(sub) };
        scan(
            sub.as_raw_fd(),
            child,
            device,
            buffer,
            out,
            omission,
            destination,
        )?;
    }
    Ok(())
}

fn manifest(names: &[u8]) -> Result<(Node<'_>, Vec<&[u8]>)> {
    let list = names
        .strip_suffix(&[0])
        .ok_or("expected NUL-terminated PATHSLIST")?;
    let mut tree = Node::default();
    let mut paths = Vec::new();
    for path in list.split(|&byte| byte == 0) {
        let mut node = &mut tree;
        if path.len() >= 1024 || path.split(|&byte| byte == b'/').count() > 128 {
            return Err("path exceeds limit");
        }
        for component in path.split(|&byte| byte == b'/') {
            if component.is_empty() || matches!(component, b"." | b"..") || node.index.is_some() {
                return Err("bad manifest path");
            }
            node = node.children.entry(component).or_default();
        }
        if !node.children.is_empty() || node.index.replace(paths.len()).is_some() {
            return Err("duplicate or conflicting manifest path");
        }
        paths.push(path);
    }
    Ok((tree, paths))
}

fn root(path: &Path) -> io::Result<fs::File> {
    fs::OpenOptions::new()
        .read(true)
        .custom_flags(ROOT_DIRECTORY | NOFOLLOW_ANY)
        .open(path)
}

fn compare(
    src: &Path,
    dst: &Path,
    names: &[u8],
    omission: bool,
) -> Result<(usize, BTreeMap<Failure, (usize, String)>)> {
    let (tree, paths) = manifest(names)?;
    let source = root(src).map_err(|_| "could not open source")?;
    if source
        .metadata()
        .map_err(|_| "source stat failed")?
        .st_flags()
        & IMMUTABLE
        == 0
    {
        return Err("source directory not sealed");
    }
    let dest = root(dst).map_err(|_| "could not open destination")?;
    let volume_id = volume(&source)?;
    if volume_id != volume(&dest)? {
        return Err("source and destination volume differ");
    }

    let mut page = vec![0u8; 64 * 1024];
    let mut src_entries = vec![Err("missing exact path"); paths.len()];
    let mut dst_entries = src_entries.clone();
    scan(
        source.as_raw_fd(),
        &tree,
        volume_id.0,
        &mut page,
        &mut src_entries,
        false,
        false,
    )?;
    scan(
        dest.as_raw_fd(),
        &tree,
        volume_id.0,
        &mut page,
        &mut dst_entries,
        omission,
        true,
    )?;

    let mut proved = 0;
    let mut rejected = BTreeMap::new();
    for (path, (src, dst)) in paths
        .into_iter()
        .zip(src_entries.into_iter().zip(dst_entries))
    {
        let reason = match (src, dst) {
            (Err(reason), _) | (_, Err(reason)) => reason,
            (Ok(a), Ok(b)) if a.executable != b.executable => "executable mode changed",
            (Ok(a), Ok(b)) if a.data_length != b.data_length => "size changed",
            (Ok(a), Ok(b)) if a.clone_id != b.clone_id => "clone ID changed",
            _ => {
                proved += 1;
                continue;
            }
        };
        rejected
            .entry(reason)
            .or_insert_with(|| (0, String::from_utf8_lossy(path).into_owned()))
            .0 += 1;
    }
    Ok((proved, rejected))
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    if args.len() != 3 {
        eprintln!("usage: proof SOURCE DEST PATHSLIST");
        return ExitCode::from(2);
    }
    let start = Instant::now();
    let names = match fs::read(&args[2]) {
        Ok(value) => value,
        Err(err) => {
            eprintln!("could not read PATHSLIST: {err}");
            return ExitCode::from(2);
        }
    };
    let count = names.iter().filter(|&&byte| byte == 0).count();
    let result = compare(
        Path::new(&args[0]),
        Path::new(&args[1]),
        &names,
        env::var_os("APFS_PROOF_OMIT_CLONE_ID").is_some(),
    );
    let milliseconds = start.elapsed().as_secs_f64() * 1000.0;
    let (proved, rejected) =
        result.unwrap_or_else(|err| (0, BTreeMap::from([(err, (count, String::new()))])));
    println!(
        "eligible={proved} fallback={} scan_ms={milliseconds:.3}",
        count - proved
    );
    for (reason, (number, example)) in &rejected {
        println!("{number} {reason} {example:?}");
    }
    ExitCode::from(u8::from(!rejected.is_empty()))
}
