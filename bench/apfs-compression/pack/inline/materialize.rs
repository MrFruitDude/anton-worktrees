//! Write only fresh files from the already verified fixture.
use std::env;
use std::ffi::{c_char, c_int, c_uint, c_void};
use std::fs::{self, File, OpenOptions, Permissions};
use std::io::{self, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::Path;
use std::time::Instant;

const HEADER: usize = 60;
const MAX_INLINE: usize = 3802;
const XATTR_SHOWCOMPRESSION: c_int = 0x20;
const XATTR_CREATE: c_int = 0x02;
const UF_COMPRESSED: c_uint = 0x20;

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

fn length(raw: &[u8]) -> u32 {
    u32::from_le_bytes(raw.try_into().expect("fixture length field"))
}

struct Blob<'a> {
    name: String,
    logical: u32,
    data: &'a [u8],
}

fn parse(mut raw: &[u8], packed: bool) -> Vec<Blob<'_>> {
    let mut result = Vec::new();
    while !raw.is_empty() {
        let (header, rest) = raw.split_at(HEADER);
        let logical = length(&header[52..56]);
        let size = length(&header[56..60]) as usize;
        assert!(size > 0);
        assert!(if packed {
            size + 16 <= MAX_INLINE
        } else {
            size == logical as usize
        });
        let (data, next) = rest.split_at(size);
        let name = header[..20]
            .iter()
            .map(|value| format!("{value:02x}"))
            .collect();
        result.push(Blob {
            name,
            logical,
            data,
        });
        raw = next;
    }
    result
}

fn check(result: c_int, operation: &str) {
    if result != 0 {
        let error = io::Error::last_os_error();
        panic!(
            "{operation}: errno {} ({error})",
            error.raw_os_error().unwrap_or(0)
        );
    }
}

fn inline(file: &File, blob: &Blob<'_>, attr: &mut Vec<u8>) {
    attr.clear();
    attr.extend_from_slice(&0x636d7066u32.to_le_bytes());
    attr.extend_from_slice(&3u32.to_le_bytes());
    attr.extend_from_slice(&u64::from(blob.logical).to_le_bytes());
    attr.extend_from_slice(blob.data);
    let fd = file.as_raw_fd();
    check(
        unsafe {
            fsetxattr(
                fd,
                c"com.apple.decmpfs".as_ptr(),
                attr.as_ptr().cast(),
                attr.len(),
                0,
                XATTR_CREATE | XATTR_SHOWCOMPRESSION,
            )
        },
        "fsetxattr(com.apple.decmpfs)",
    );
    check(
        unsafe { fchflags(fd, UF_COMPRESSED) },
        "fchflags(UF_COMPRESSED)",
    );
}

fn main() -> io::Result<()> {
    let args: Vec<_> = env::args_os().collect();
    assert_eq!(
        args.len(),
        4,
        "usage: materialize pack|plain fixture output"
    );
    assert!(args[1] == "pack" || args[1] == "plain");
    let packed = args[1] == "pack";
    let clock = Instant::now();
    let fixture = fs::read(&args[2])?;
    let blobs = parse(&fixture, packed);
    let parse = clock.elapsed();
    let destination = Path::new(&args[3]);
    assert!(destination.is_dir() && destination.read_dir()?.next().is_none());
    let clock = Instant::now();
    let mut attr = Vec::with_capacity(MAX_INLINE);
    for blob in &blobs {
        let mut file = OpenOptions::new()
            .create_new(true)
            .write(true)
            .mode(0o644)
            .open(destination.join(&blob.name))?;
        if packed {
            inline(&file, blob, &mut attr);
        } else {
            file.write_all(blob.data)?;
        }
        file.set_permissions(Permissions::from_mode(0o644))?;
    }
    println!(
        "{{\"files\":{},\"read_and_parse_wall_seconds\":{},\"write_stage_wall_seconds\":{}}}",
        blobs.len(),
        parse.as_secs_f64(),
        clock.elapsed().as_secs_f64()
    );
    Ok(())
}
