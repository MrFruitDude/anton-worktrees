//! Write a new private T3 metadata file using APFS's native compressed representation.
//! The caller publishes only a fully verified result; all ordinary file reads stay native.
use std::ffi::CStr;
use std::fs::{self, File, OpenOptions};
use std::io::{self, ErrorKind, Read};
use std::os::fd::AsRawFd;
use std::os::raw::{c_char, c_int, c_ulong, c_void};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

#[path = "resource_fork.rs"]
mod resource_fork;

const CHUNK: usize = 64 * 1024;
const LIMIT: usize = 1024 * 1024;
const TABLE: usize = 260;
const COMPRESSED: u32 = 0x20;

#[link(name = "z")]
unsafe extern "C" {
    fn compress2(
        out: *mut u8,
        size: *mut c_ulong,
        src: *const u8,
        len: c_ulong,
        level: c_int,
    ) -> c_int;
    fn compressBound(len: c_ulong) -> c_ulong;
}
unsafe extern "C" {
    fn fsetxattr(
        fd: c_int,
        name: *const c_char,
        data: *const c_void,
        len: usize,
        pos: u32,
        flags: c_int,
    ) -> c_int;
    fn fchflags(fd: c_int, flags: u32) -> c_int;
}

fn reject() -> io::Error {
    ErrorKind::InvalidData.into()
}

fn encode(bytes: &[u8]) -> io::Result<Vec<u8>> {
    let count = bytes.len().div_ceil(CHUNK);
    let table_len = 4 + count * 8;
    // Preserve the same resource map as the validated single-chunk writer.
    let layout = resource_fork::resource_fork(&[])?;
    let mut fork = layout[..TABLE].to_vec();
    fork.resize(TABLE + table_len, 0);
    fork[TABLE..TABLE + 4].copy_from_slice(&(count as u32).to_le_bytes());
    let mut block = vec![0u8; unsafe { compressBound(CHUNK as c_ulong) as usize }];
    for (i, part) in bytes.chunks(CHUNK).enumerate() {
        let mut len = block.len() as c_ulong;
        if unsafe {
            compress2(
                block.as_mut_ptr(),
                &mut len,
                part.as_ptr(),
                part.len() as c_ulong,
                3,
            )
        } != 0
            || len as usize > CHUNK
        {
            return Err(reject());
        }
        let cursor = TABLE + 4 + i * 8;
        let start = (fork.len() - TABLE) as u32;
        fork[cursor..cursor + 4].copy_from_slice(&start.to_le_bytes());
        fork[cursor + 4..cursor + 8].copy_from_slice(&(len as u32).to_le_bytes());
        fork.extend_from_slice(&block[..len as usize]);
    }
    let end = fork.len() as u32;
    fork[4..8].copy_from_slice(&end.to_be_bytes());
    fork[8..12].copy_from_slice(&(end - 256).to_be_bytes());
    fork[256..260].copy_from_slice(&(end - TABLE as u32).to_be_bytes());
    fork.extend_from_slice(&layout[TABLE + 12..]);
    if fork.len().div_ceil(4096) >= bytes.len().div_ceil(4096) {
        return Err(reject());
    }
    Ok(fork)
}

fn attr(file: &File, name: &CStr, bytes: &[u8], flags: c_int) -> io::Result<()> {
    if unsafe {
        fsetxattr(
            file.as_raw_fd(),
            name.as_ptr(),
            bytes.as_ptr().cast(),
            bytes.len(),
            0,
            flags,
        )
    } != 0
    {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

fn write_new(path: &Path, input: &[u8], mode: u32) -> io::Result<()> {
    let fork = encode(input)?;
    let file = OpenOptions::new()
        .create_new(true)
        .write(true)
        .read(true)
        .mode(mode)
        .open(path)?;
    let install = || -> io::Result<()> {
        attr(&file, c"com.apple.ResourceFork", &fork, 0x02)?;
        let mut attrs = Vec::with_capacity(16);
        attrs.extend_from_slice(&0x636d7066u32.to_le_bytes());
        attrs.extend_from_slice(&4u32.to_le_bytes());
        attrs.extend_from_slice(&(input.len() as u64).to_le_bytes());
        attr(&file, c"com.apple.decmpfs", &attrs, 0x22)?;
        if unsafe { fchflags(file.as_raw_fd(), COMPRESSED) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    };
    let result = install();
    drop(file);
    let result = result.and_then(|_| {
        let mut bytes = Vec::with_capacity(input.len());
        File::open(path)?
            .take(input.len() as u64 + 1)
            .read_to_end(&mut bytes)?;
        if bytes != input {
            return Err(reject());
        }
        Ok(())
    });
    if result.is_err() {
        fs::remove_file(path)?;
    }
    result
}

/// # Safety
/// path is NUL terminated; src holds len readable bytes for the duration of the call.
/// The destination must be in a private staging directory controlled by the caller.
#[no_mangle]
pub unsafe extern "C" fn anton_write_meta(
    path: *const c_char,
    src: *const u8,
    len: usize,
    mode: u32,
) -> c_int {
    if path.is_null() || src.is_null() || !(16384..=LIMIT).contains(&len) || mode & !0o777 != 0 {
        return 1;
    }
    let path = Path::new(std::ffi::OsStr::from_bytes(
        unsafe { CStr::from_ptr(path) }.to_bytes(),
    ));
    let data = unsafe { std::slice::from_raw_parts(src, len) };
    match std::panic::catch_unwind(|| write_new(path, data, mode)) {
        Ok(Ok(())) => 0,
        _ => 1,
    }
}
