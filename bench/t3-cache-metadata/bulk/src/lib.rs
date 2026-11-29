//! APFS metadata reader for T3's own private index. Any unsupported lookup
//! returns failure and the caller runs its original lstat implementation.
use std::collections::{HashMap, HashSet};
use std::ffi::{CStr, CString, OsStr};
use std::fs::OpenOptions;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

const COMMON: u32 = libc::ATTR_CMN_RETURNED_ATTRS
    | libc::ATTR_CMN_NAME
    | libc::ATTR_CMN_DEVID
    | libc::ATTR_CMN_OBJTYPE
    | libc::ATTR_CMN_MODTIME
    | libc::ATTR_CMN_CHGTIME
    | libc::ATTR_CMN_OWNERID
    | libc::ATTR_CMN_GRPID
    | libc::ATTR_CMN_ACCESSMASK
    | libc::ATTR_CMN_FILEID;
const DIRECTORY: i32 = libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC;
const WIDTH: usize = 40;

#[derive(Default)]
struct Node<'a> {
    index: Option<usize>,
    children: HashMap<&'a [u8], Node<'a>>,
}

fn u32_at(record: &[u8], pos: usize) -> Result<u32, ()> {
    Ok(u32::from_ne_bytes(
        record
            .get(pos..pos + 4)
            .ok_or(())?
            .try_into()
            .map_err(|_| ())?,
    ))
}
fn u64_at(record: &[u8], pos: usize) -> Result<u64, ()> {
    Ok(u64::from_ne_bytes(
        record
            .get(pos..pos + 8)
            .ok_or(())?
            .try_into()
            .map_err(|_| ())?,
    ))
}
fn fields(record: &[u8]) -> Result<[u32; 10], ()> {
    if u32_at(record, 4)? != COMMON || u32_at(record, 16)? != libc::ATTR_FILE_DATALENGTH {
        return Err(());
    }
    let time = |p| -> Result<(u32, u32), ()> {
        let sec = u64_at(record, p)?;
        let ns = u64_at(record, p + 8)?;
        if sec > i64::MAX as u64 || ns >= 1_000_000_000 {
            return Err(());
        }
        Ok((sec as u32, ns as u32))
    };
    let (mtime, mn) = time(40)?;
    let (ctime, cn) = time(56)?;
    Ok([
        ctime,
        cn,
        mtime,
        mn,
        u32_at(record, 32)?,
        u64_at(record, 84)? as u32,
        u32_at(record, 72)?,
        u32_at(record, 76)?,
        u64_at(record, 92)? as u32,
        (u32_at(record, 80)? & 0o7777) | 0o100000,
    ])
}

fn scan(fd: i32, tree: &Node<'_>, out: &mut [u8]) -> Result<(), ()> {
    let mut attrs = libc::attrlist {
        bitmapcount: 5,
        reserved: 0,
        commonattr: COMMON,
        volattr: 0,
        dirattr: 0,
        fileattr: libc::ATTR_FILE_DATALENGTH,
        forkattr: 0,
    };
    let mut buf = vec![0u8; 64 * 1024];
    let mut pending = Vec::new();
    let mut seen = HashSet::with_capacity(tree.children.len());
    loop {
        let count = unsafe {
            libc::getattrlistbulk(
                fd,
                (&mut attrs as *mut libc::attrlist).cast(),
                buf.as_mut_ptr().cast(),
                buf.len(),
                0,
            )
        };
        if count < 0 {
            return Err(());
        }
        if count == 0 {
            break;
        }
        let mut tail = buf.as_slice();
        for _ in 0..count {
            let size = u32_at(tail, 0)? as usize;
            let r = tail.get(..size).ok_or(())?;
            tail = &tail[size..];
            if u32_at(r, 4)? & (libc::ATTR_CMN_NAME | libc::ATTR_CMN_RETURNED_ATTRS)
                != (libc::ATTR_CMN_NAME | libc::ATTR_CMN_RETURNED_ATTRS)
            {
                return Err(());
            }
            let name_offset = 24usize.checked_add(u32_at(r, 24)? as usize).ok_or(())?;
            let name_len = u32_at(r, 28)? as usize;
            let name = r
                .get(name_offset..)
                .and_then(|s| s.get(..name_len))
                .and_then(|s| s.strip_suffix(&[0]))
                .ok_or(())?;
            let Some((key, child)) = tree.children.get_key_value(name) else {
                continue;
            };
            if u32_at(r, 4)? != COMMON {
                return Err(());
            }
            if !seen.insert(*key) {
                return Err(());
            }
            let kind = u32_at(r, 36)?;
            if let Some(index) = child.index {
                // Symlink size, directory st_size and unusual types use T3's existing lstat path.
                if kind != 1 {
                    return Err(());
                }
                let bytes = &mut out[index * WIDTH..(index + 1) * WIDTH];
                for (slot, value) in bytes.chunks_exact_mut(4).zip(fields(r)?) {
                    slot.copy_from_slice(&value.to_le_bytes());
                }
            }
            if !child.children.is_empty() {
                if kind != 2 {
                    return Err(());
                }
                pending.push((*key, child));
            }
        }
    }
    // Includes missing entries, APFS case folding and alternate Unicode spellings.
    if seen.len() != tree.children.len() {
        return Err(());
    }
    drop(buf);
    for (name, child) in pending {
        let name = CString::new(name).map_err(|_| ())?;
        let sub = unsafe { libc::openat(fd, name.as_ptr(), DIRECTORY) };
        if sub < 0 {
            return Err(());
        }
        let sub = unsafe { OwnedFd::from_raw_fd(sub) };
        scan(sub.as_raw_fd(), child, out)?;
    }
    Ok(())
}

fn collect(root: &CStr, names: &[u8], out: &mut [u8]) -> Result<(), ()> {
    let mut tree = Node::default();
    let mut count = 0;
    for path in names.split(|&b| b == 0) {
        if path.len() >= libc::PATH_MAX as usize || path.split(|&b| b == b'/').count() > 128 {
            return Err(());
        }
        let mut node = &mut tree;
        for component in path.split(|&b| b == b'/') {
            if component.is_empty() || matches!(component, b"." | b"..") {
                return Err(());
            }
            node = node.children.entry(component).or_default();
        }
        if node.index.replace(count).is_some() {
            return Err(());
        }
        count += 1;
    }
    if count.checked_mul(WIDTH) != Some(out.len()) {
        return Err(());
    }
    let root = Path::new(OsStr::from_bytes(root.to_bytes()));
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(DIRECTORY)
        .open(root)
        .map_err(|_| ())?;
    scan(file.as_raw_fd(), &tree, out)
}

/// # Safety
/// root is NUL terminated. names and output must be distinct, valid buffers of
/// the supplied lengths and live until this call returns. A nonzero result
/// invalidates the entire output.
#[no_mangle]
pub unsafe extern "C" fn anton_git_stats(
    root: *const libc::c_char,
    names: *const u8,
    len: usize,
    output: *mut u8,
    size: usize,
) -> libc::c_int {
    if root.is_null() || names.is_null() || output.is_null() || len > 256 << 20 || size > 256 << 20
    {
        return 1;
    }
    let result = std::panic::catch_unwind(|| {
        collect(
            unsafe { CStr::from_ptr(root) },
            unsafe { std::slice::from_raw_parts(names, len) },
            unsafe { std::slice::from_raw_parts_mut(output, size) },
        )
    });
    if matches!(result, Ok(Ok(()))) {
        0
    } else {
        1
    }
}

/// # Safety
/// The root and name buffers follow anton_git_stats. offsets is a distinct
/// little-endian byte buffer with one 32-bit index offset per path. index
/// is a writable private copy of the already parsed native Git index.
/// The caller discards that copy on any nonzero result.
#[no_mangle]
pub unsafe extern "C" fn anton_restat_regular(
    root: *const libc::c_char,
    names: *const u8,
    len: usize,
    offsets: *const u8,
    count: usize,
    index: *mut u8,
    size: usize,
    verify: u32,
) -> libc::c_int {
    if root.is_null()
        || names.is_null()
        || offsets.is_null()
        || index.is_null()
        || len > 256 << 20
        || size > 256 << 20
        || size < 32
        || count > size / 62
    {
        return 1;
    }
    let result = std::panic::catch_unwind(|| -> Result<(), ()> {
        let root = unsafe { CStr::from_ptr(root) };
        let names = unsafe { std::slice::from_raw_parts(names, len) };
        let offsets = unsafe { std::slice::from_raw_parts(offsets, 4 * count) };
        let index = unsafe { std::slice::from_raw_parts_mut(index, size) };
        let mut stats = vec![0u8; count * WIDTH];
        collect(root, names, &mut stats)?;
        let mut seen = std::collections::HashSet::with_capacity(count);
        let mut next = 12;
        for (entry, raw) in offsets.chunks_exact(4).zip(stats.chunks_exact(WIDTH)) {
            let offset = u32::from_le_bytes(entry.try_into().map_err(|_| ())?) as usize;
            if offset < next || offset + 62 > size - 20 {
                return Err(());
            }
            next = offset + 62;
            let record = &mut index[offset..offset + 40];
            let be = |o| {
                Ok::<u32, ()>(u32::from_be_bytes(
                    record[o..o + 4].try_into().map_err(|_| ())?,
                ))
            };
            let le = |o| {
                Ok::<u32, ()>(u32::from_le_bytes(
                    raw[o..o + 4].try_into().map_err(|_| ())?,
                ))
            };
            let mode = be(24)?;
            if mode & 0o170000 != 0o100000
                || (mode & 0o111 != 0) != (le(36)? & 0o111 != 0)
                || !seen.insert((le(16)?, le(20)?))
            {
                return Err(());
            }
            if verify != 0 && (be(8)? != le(8)? || be(12)? != le(12)? || be(36)? != le(32)?) {
                return Err(());
            }
            for (dst, src) in [
                (0, 0),
                (4, 4),
                (8, 8),
                (12, 12),
                (16, 16),
                (20, 20),
                (28, 24),
                (32, 28),
                (36, 32),
            ] {
                record[dst..dst + 4].copy_from_slice(&le(src)?.to_be_bytes());
            }
        }
        Ok(())
    });
    if matches!(result, Ok(Ok(()))) {
        0
    } else {
        1
    }
}
