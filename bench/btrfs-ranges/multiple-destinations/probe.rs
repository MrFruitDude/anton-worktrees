//! Apply one FIDEDUPERANGE request to at most eight ordinary, independent files.
use std::fs::{self, File};
use std::io;
use std::os::{
    fd::AsRawFd,
    raw::{c_int, c_ulong},
};
use std::path::PathBuf;

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct Destination {
    fd: i64,
    offset: u64,
    bytes: u64,
    status: i32,
    reserved: u32,
}

#[repr(C)]
#[derive(Default)]
struct Request {
    source_offset: u64,
    length: u64,
    count: u16,
    reserved1: u16,
    reserved2: u32,
    dest: [Destination; 8],
}

unsafe extern "C" {
    fn ioctl(fd: c_int, request: c_ulong, ...) -> c_int;
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args_os().skip(1);
    let width: usize = args
        .next()
        .ok_or("missing width")?
        .to_str()
        .ok_or("invalid width")?
        .parse()?;
    let source = PathBuf::from(args.next().ok_or("missing source")?);
    let roots: Vec<PathBuf> = args.map(PathBuf::from).collect();
    if !(1..=8).contains(&width) || roots.is_empty() {
        return Err("expected a batch width of 1 through 8 and at least one target".into());
    }
    let mut names = Vec::new();
    for entry in fs::read_dir(&source)? {
        let entry = entry?;
        if entry.file_type()?.is_file()
            && entry.file_name().as_encoded_bytes().starts_with(b"file-")
        {
            names.push(entry.file_name());
        }
    }
    names.sort();
    let (mut calls, mut accepted, mut different) = (0, 0u64, 0);
    for name in names {
        let src = File::open(source.join(&name))?;
        let length = src.metadata()?.len();
        for chunk in roots.chunks(width) {
            let mut request = Request {
                length,
                count: chunk.len() as u16,
                ..Request::default()
            };
            let mut files = Vec::with_capacity(chunk.len());
            for (i, root) in chunk.iter().enumerate() {
                let file = File::options()
                    .read(true)
                    .write(true)
                    .open(root.join(&name))?;
                request.dest[i].fd = i64::from(file.as_raw_fd());
                files.push(file);
            }
            // The Linux UAPI reads exactly count records after the 24-byte header.
            let rc = unsafe { ioctl(src.as_raw_fd(), 0xc0189436, &mut request) };
            if rc < 0 {
                return Err(io::Error::last_os_error().into());
            }
            calls += 1;
            for dest in &request.dest[..chunk.len()] {
                match (dest.status, dest.bytes) {
                    (0, n) if n == length => accepted += n,
                    (1, 0) => different += 1,
                    other => return Err(format!("unexpected range result {other:?}").into()),
                }
            }
        }
    }
    println!("{calls} {accepted} {different}");
    Ok(())
}
