//! Store the original single-block Git zlib stream in an APFS decmpfs resource fork.
use std::env;
use std::ffi::{c_char, c_int, c_uint, c_void};
use std::fs::{self, File, OpenOptions, Permissions};
use std::io;
use std::os::fd::AsRawFd;
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::{Component, Path};

const XATTR_CREATE: c_int = 0x02;
const XATTR_SHOWCOMPRESSION: c_int = 0x20;
const UF_COMPRESSED: c_uint = 0x20;
const RESOURCE_FORK_HEADER: usize = 260;
const RESOURCE_FORK_FOOTER: [u8; 50] = [
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0x1c, 0, 0x32, 0, 0, b'c', b'm', b'p', b'f', 0, 0, 0, 0x0a, 0, 1, 0xff, 0xff,
    0, 0, 0, 0, 0, 0, 0, 0,
];

unsafe extern "C" {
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

fn set_xattr(file: &File, name: &std::ffi::CStr, data: &[u8], options: c_int) -> io::Result<()> {
    let rc = unsafe {
        fsetxattr(file.as_raw_fd(), name.as_ptr(), data.as_ptr().cast(), data.len(), 0, options)
    };
    if rc == 0 { Ok(()) } else { Err(io::Error::last_os_error()) }
}

fn resource_fork(compressed: &[u8]) -> io::Result<Vec<u8>> {
    let size = RESOURCE_FORK_HEADER + 4 + 8 + compressed.len() + RESOURCE_FORK_FOOTER.len();
    let rsrc_bytes = u32::try_from(size - RESOURCE_FORK_FOOTER.len())
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "resource fork too large"))?;
    let compressed_len = u32::try_from(compressed.len())
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "compressed stream too large"))?;

    let mut fork = vec![0u8; size];
    fork[0..4].copy_from_slice(&0x100u32.to_be_bytes());
    fork[4..8].copy_from_slice(&rsrc_bytes.to_be_bytes());
    fork[8..12].copy_from_slice(&(rsrc_bytes - 256).to_be_bytes());
    fork[12..16].copy_from_slice(&0x32u32.to_be_bytes());
    fork[256..260].copy_from_slice(&(rsrc_bytes - 260).to_be_bytes());
    let block_table = RESOURCE_FORK_HEADER;
    fork[block_table..block_table + 4].copy_from_slice(&1u32.to_le_bytes());
    fork[block_table + 4..block_table + 8].copy_from_slice(&12u32.to_le_bytes());
    fork[block_table + 8..block_table + 12].copy_from_slice(&compressed_len.to_le_bytes());
    let compressed_at = RESOURCE_FORK_HEADER + 4 + 8;
    fork[compressed_at..compressed_at + compressed.len()].copy_from_slice(compressed);
    let footer_at = compressed_at + compressed.len();
    fork[footer_at..].copy_from_slice(&RESOURCE_FORK_FOOTER);
    Ok(fork)
}

fn safe_relative_path(raw: &[u8]) -> io::Result<&Path> {
    let text = std::str::from_utf8(raw)
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "non-UTF8 fixture path"))?;
    let path = Path::new(text);
    if path.is_absolute() || path.components().any(|c| !matches!(c, Component::Normal(_))) {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "unsafe fixture path"));
    }
    Ok(path)
}

fn main() -> io::Result<()> {
    let args: Vec<_> = env::args_os().collect();
    if args.len() != 3 {
        return Err(io::Error::new(io::ErrorKind::InvalidInput,
            "usage: materialize RESOURCE_BUNDLE EMPTY_OUTPUT_DIR"));
    }
    let bundle = fs::read(&args[1])?;
    let output = Path::new(&args[2]);
    if !output.is_dir() || output.read_dir()?.next().is_some() {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "output must be empty directory"));
    }
    let mut pos = 0usize;
    let mut count = 0usize;
    while pos < bundle.len() {
        let fixed = bundle.get(pos..pos + 64)
            .ok_or_else(|| io::Error::new(io::ErrorKind::UnexpectedEof, "truncated record"))?;
        let logical = u32::from_le_bytes(fixed[52..56].try_into().unwrap());
        let compressed_len = u32::from_le_bytes(fixed[56..60].try_into().unwrap()) as usize;
        let path_len = u16::from_le_bytes(fixed[60..62].try_into().unwrap()) as usize;
        let mode = u16::from_le_bytes(fixed[62..64].try_into().unwrap()) as u32;
        pos += 64;
        let path = safe_relative_path(bundle.get(pos..pos + path_len)
            .ok_or_else(|| io::Error::new(io::ErrorKind::UnexpectedEof, "truncated path"))?)?;
        pos += path_len;
        let compressed = bundle.get(pos..pos + compressed_len)
            .ok_or_else(|| io::Error::new(io::ErrorKind::UnexpectedEof, "truncated zlib stream"))?;
        pos += compressed_len;
        if logical == 0 || logical > 64 * 1024 || compressed_len <= 3786 || compressed_len >= logical as usize {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "record outside single-chunk limits"));
        }
        let destination = output.join(path);
        if let Some(parent) = destination.parent() { fs::create_dir_all(parent)?; }
        let file = OpenOptions::new().write(true).create_new(true).mode(mode).open(&destination)?;
        set_xattr(&file, c"com.apple.ResourceFork", &resource_fork(compressed)?, XATTR_CREATE)?;
        let mut decmpfs = Vec::with_capacity(16);
        decmpfs.extend_from_slice(&0x636d7066u32.to_le_bytes());
        decmpfs.extend_from_slice(&4u32.to_le_bytes());
        decmpfs.extend_from_slice(&u64::from(logical).to_le_bytes());
        set_xattr(&file, c"com.apple.decmpfs", &decmpfs, XATTR_CREATE | XATTR_SHOWCOMPRESSION)?;
        let rc = unsafe { fchflags(file.as_raw_fd(), UF_COMPRESSED) };
        if rc != 0 { return Err(io::Error::last_os_error()); }
        file.set_permissions(Permissions::from_mode(mode))?;
        drop(file);
        count += 1;
    }
    println!("{{\"files\":{count},\"packed_stream_bytes_written\":{}}}", bundle.len());
    Ok(())
}
