//! Same-machine SHA-1 oracle against the raw Git tree manifest.
use std::{
    env,
    ffi::c_void,
    fs::{self, OpenOptions},
    io::{self, Read, Write},
    os::unix::{
        ffi::OsStrExt,
        fs::{MetadataExt, OpenOptionsExt},
    },
    path::Path,
    time::Instant,
};

unsafe extern "C" {
    fn CC_SHA1(data: *const c_void, len: u32, digest: *mut u8) -> *mut u8;
}

fn stamped(meta: &fs::Metadata) -> (u64, u64, u32, u64, i64, i64, i64, i64) {
    (
        meta.dev(),
        meta.ino(),
        meta.mode(),
        meta.size(),
        meta.mtime(),
        meta.mtime_nsec(),
        meta.ctime(),
        meta.ctime_nsec(),
    )
}

fn main() -> io::Result<()> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    assert_eq!(args.len(), 2, "usage: sha ROOT GIT-TREE-LIST");
    let start = Instant::now();
    let rows = fs::read(&args[1])?;
    let root = Path::new(&args[0]);
    let mut body = Vec::new();
    let mut count = 0;
    let mut rejected = 0;
    let mut bytes = 0;
    for row in rows.strip_suffix(&[0]).unwrap().split(|&byte| byte == 0) {
        let tab = row.iter().position(|&byte| byte == b'\t').unwrap();
        let info = &row[..tab];
        let name = &row[tab + 1..];
        let path = root.join(std::ffi::OsStr::from_bytes(name));
        let expected_mode = match info.get(..12).unwrap() {
            b"100644 blob " => false,
            b"100755 blob " => true,
            _ => panic!("unsupported tree entry"),
        };
        let expected = &info[12..];
        assert_eq!(expected.len(), 40);
        count += 1;
        let mut file = match OpenOptions::new()
            .read(true)
            .custom_flags(0x2000_0004)
            .open(&path)
        {
            // Darwin O_NOFOLLOW_ANY | O_NONBLOCK
            Ok(file) => file,
            Err(_) => {
                rejected += 1;
                continue;
            }
        };
        let before = file.metadata()?;
        if !before.is_file() || (before.mode() & 0o100 != 0) != expected_mode {
            rejected += 1;
            continue;
        }
        body.clear();
        write!(body, "blob {}\0", before.len())?;
        let header_bytes = body.len();
        file.read_to_end(&mut body)?;
        let after = file.metadata()?;
        bytes += body.len() - header_bytes;
        let mut digest = [0; 20];
        unsafe {
            CC_SHA1(
                body.as_ptr().cast(),
                u32::try_from(body.len()).unwrap(),
                digest.as_mut_ptr(),
            )
        };
        let hex = b"0123456789abcdef";
        if stamped(&before) != stamped(&after)
            || body.len() - header_bytes != before.len() as usize
            || digest
                .into_iter()
                .zip(expected.chunks_exact(2))
                .any(|(byte, pair)| [hex[(byte >> 4) as usize], hex[(byte & 0xf) as usize]] != pair)
        {
            rejected += 1;
        }
    }
    let milliseconds = start.elapsed().as_secs_f64() * 1000.0;
    println!("checked={count} rejected={rejected} bytes={bytes} sha_ms={milliseconds:.3}");
    if rejected > 0 {
        std::process::exit(1);
    }
    Ok(())
}
