//! Qualification-only comparator for raw SHA-1 blobs with pinned checkout inodes.
use std::{
    collections::HashMap,
    env,
    ffi::CStr,
    fs::{self, File},
    io::{self, Read},
    mem::ManuallyDrop,
    os::{
        fd::FromRawFd,
        raw::{c_char, c_int, c_ulong, c_void},
        unix::fs::MetadataExt,
    },
    sync::{
        atomic::{AtomicUsize, Ordering},
        OnceLock,
    },
};

#[repr(C)]
struct Attributes {
    count: u16,
    reserved: u16,
    common: u32,
    volume: u32,
    directory: u32,
    file: u32,
    fork: u32,
}
unsafe extern "C" {
    fn fgetattrlist(
        fd: c_int,
        attr: *const Attributes,
        buffer: *mut c_void,
        len: usize,
        options: c_ulong,
    ) -> c_int;
    fn atexit(func: extern "C" fn()) -> c_int;
}
struct Stamp {
    dev: u64,
    ino: u64,
    len: u64,
    generation: u32,
    cr_free: bool,
    oid: [u8; 20],
}
static RECEIPTS: OnceLock<HashMap<Vec<u8>, Stamp>> = OnceLock::new();
static CALLS: AtomicUsize = AtomicUsize::new(0);
static HITS: AtomicUsize = AtomicUsize::new(0);
extern "C" fn audit() {
    if let Some(path) = env::var_os("ANTON_PROBE_AUDIT") {
        let _ = fs::write(
            path,
            format!(
                "{} {}\n",
                CALLS.load(Ordering::Relaxed),
                HITS.load(Ordering::Relaxed)
            ),
        );
    }
}
fn fixed<const N: usize>(input: &mut &[u8]) -> io::Result<[u8; N]> {
    let mut bytes = [0; N];
    input.read_exact(&mut bytes)?;
    Ok(bytes)
}
fn load() -> Option<HashMap<Vec<u8>, Stamp>> {
    let data = fs::read(env::var_os("ANTON_PROBE_RECEIPT")?).ok()?;
    let mut input = &data[..];
    if fixed::<8>(&mut input).ok()? != *b"ANTGEN01" {
        return None;
    }
    let mut map = HashMap::new();
    while !input.is_empty() {
        let n = u32::from_le_bytes(fixed(&mut input).ok()?) as usize;
        let len = u64::from_le_bytes(fixed(&mut input).ok()?);
        let dev = u64::from_le_bytes(fixed(&mut input).ok()?);
        let ino = u64::from_le_bytes(fixed(&mut input).ok()?);
        let generation = u32::from_le_bytes(fixed(&mut input).ok()?);
        let cr_free = fixed::<1>(&mut input).ok()? == [1];
        let oid = fixed(&mut input).ok()?;
        let name = input.get(..n)?.to_vec();
        input = &input[n..];
        if map
            .insert(
                name,
                Stamp {
                    dev,
                    ino,
                    len,
                    generation,
                    cr_free,
                    oid,
                },
            )
            .is_some()
        {
            return None;
        }
    }
    Some(map)
}
fn generation(fd: c_int) -> Option<u32> {
    const ATTR: u32 = 0x8008_0000;
    let query = Attributes {
        count: 5,
        reserved: 0,
        common: ATTR,
        volume: 0,
        directory: 0,
        file: 0,
        fork: 0,
    };
    let mut output = [0u32; 7];
    let rc = unsafe { fgetattrlist(fd, &query, output.as_mut_ptr().cast(), 28, 0x20) };
    (rc == 0 && output[0] == 28 && output[1] == ATTR && output[6] != 0).then_some(output[6])
}
// Called only by the disposable Git helper for a regular file it already opened.
#[no_mangle]
pub unsafe extern "C" fn anton_probe_verify(
    fd: c_int,
    path: *const c_char,
    oid: *const u8,
    eol_conversion: c_int,
) -> c_int {
    let receipts = RECEIPTS.get_or_init(|| {
        unsafe { atexit(audit) };
        load().unwrap_or_default()
    });
    CALLS.fetch_add(1, Ordering::Relaxed);
    let Some(r) = receipts.get(unsafe { CStr::from_ptr(path) }.to_bytes()) else {
        return 0;
    };
    if (eol_conversion != 0 && !r.cr_free) || r.oid != unsafe { std::slice::from_raw_parts(oid, 20) } {
        return 0;
    }
    let file = ManuallyDrop::new(unsafe { File::from_raw_fd(fd) });
    let Ok(m) = file.metadata() else {
        return 0;
    };
    if !m.is_file()
        || (m.dev(), m.ino(), m.len()) != (r.dev, r.ino, r.len)
        || generation(fd) != Some(r.generation)
    {
        return 0;
    }
    HITS.fetch_add(1, Ordering::Relaxed);
    1
}
