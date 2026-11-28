// FIDEDUPERANGE with one destination for disposable Cargo-output fixtures.
use std::ffi::{c_int, c_ulong};
use std::fs::OpenOptions;
use std::io::{self, Error};
use std::os::fd::AsRawFd;
use std::os::unix::fs::MetadataExt;
use std::path::Path;

unsafe extern "C" {
    fn ioctl(fd: c_int, operation: c_ulong, ...) -> c_int;
}

#[repr(C)]
struct Range {
    src_offset: u64,
    src_length: u64,
    destinations: u16,
    reserved1: u16,
    reserved2: u32,
    dest_fd: i64,
    dest_offset: u64,
    bytes_deduped: u64,
    status: i32,
    reserved3: u32,
}

fn run(source: &Path, destination: &Path) -> io::Result<()> {
    let source = OpenOptions::new().read(true).open(source)?;
    let destination = OpenOptions::new()
        .read(true)
        .write(true)
        .open(destination)?;
    let src = source.metadata()?;
    let dst = destination.metadata()?;
    assert!(src.is_file() && dst.is_file() && src.len() == dst.len() && src.len() > 0);
    if (src.dev(), src.ino()) == (dst.dev(), dst.ino()) {
        println!(r#"{{"attempted":false,"same_inode":true,"accepted_bytes":0}}"#);
        return Ok(());
    }
    let mut request = Range {
        src_offset: 0,
        src_length: src.len(),
        destinations: 1,
        reserved1: 0,
        reserved2: 0,
        dest_fd: destination.as_raw_fd().into(),
        dest_offset: 0,
        bytes_deduped: 0,
        status: 0,
        reserved3: 0,
    };
    // Linux compares both file ranges under filesystem locks before changing extents.
    let result = unsafe { ioctl(source.as_raw_fd(), 0xc0189436, &mut request as *mut Range) };
    if result < 0 {
        return Err(Error::last_os_error());
    }
    println!(
        r#"{{"attempted":true,"status":{},"accepted_bytes":{}}}"#,
        request.status, request.bytes_deduped,
    );
    Ok(())
}

fn main() -> io::Result<()> {
    let inputs: Vec<_> = std::env::args_os().skip(1).collect();
    assert_eq!(
        inputs.len(),
        3,
        "usage: probe DISPOSABLE_ROOT SOURCE DESTINATION"
    );
    let root = Path::new(&inputs[0]).canonicalize()?;
    let source = root.join(&inputs[1]).canonicalize()?;
    let destination = root.join(&inputs[2]).canonicalize()?;
    assert!(root.join(".disposable-proof").is_file());
    assert!(source.starts_with(&root) && destination.starts_with(&root));
    run(&source, &destination)
}
