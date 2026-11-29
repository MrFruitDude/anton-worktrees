//! Research comparator. A sealed seed keeps each certified APFS data stream live.
use std::{
    collections::HashMap,
    env,
    ffi::CStr,
    fs::{self, File, OpenOptions},
    io::{self, Read},
    os::{
        raw::{c_char, c_int, c_ulong, c_void},
        unix::fs::{MetadataExt, OpenOptionsExt},
    },
    path::PathBuf,
    sync::{
        atomic::{AtomicUsize, Ordering},
        OnceLock,
    },
};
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
    fn fgetattrlist(
        fd: c_int,
        attr: *const AttrList,
        buf: *mut c_void,
        len: usize,
        flags: c_ulong,
    ) -> c_int;
    fn CC_SHA256(data: *const c_void, len: u32, digest: *mut u8) -> *mut u8;
    fn atexit(func: extern "C" fn()) -> c_int;
}
struct Stamp {
    device: u32,
    stream: u64,
    length: u64,
    oid: [u8; 20],
    cr_free: bool,
}
struct Cache {
    entries: HashMap<Vec<u8>, Stamp>,
    _lock: File,
}
static CACHE: OnceLock<Option<Cache>> = OnceLock::new();
static CHECKS: AtomicUsize = AtomicUsize::new(0);
static HITS: AtomicUsize = AtomicUsize::new(0);
extern "C" fn audit() {
    if let Some(path) = env::var_os("ANTON_PROBE_AUDIT") {
        let _ = fs::write(
            path,
            format!(
                "{} {}\n",
                CHECKS.load(Ordering::Relaxed),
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
fn volume_identity(file: &File) -> Option<[u8; 16]> {
    use std::os::fd::AsRawFd;
    const RETURNED: u32 = 0x8000_0000;
    const UUID: u32 = 0x0004_0000;
    let a = AttrList {
        count: 5,
        reserved: 0,
        common: RETURNED,
        volume: RETURNED | UUID,
        directory: 0,
        file: 0,
        extended: 0,
    };
    let mut data = [0u32; 10];
    if unsafe { fgetattrlist(file.as_raw_fd(), &a, data.as_mut_ptr().cast(), 40, 0) } != 0
        || data[..6] != [40, RETURNED, UUID, 0, 0, 0]
    {
        return None;
    }
    let mut uuid = [0; 16];
    for (bytes, num) in uuid.chunks_exact_mut(4).zip(&data[6..]) {
        bytes.copy_from_slice(&num.to_ne_bytes());
    }
    (uuid != [0; 16]).then_some(uuid)
}
fn cache() -> Option<Cache> {
    let cert = PathBuf::from(env::var_os("ANTON_PROBE_CERT")?);
    let bundle = cert.parent()?;
    // The same lock protects pruning, clearing and warming in the packaged adapter.
    const O_NOFOLLOW: i32 = 0x100;
    let open = |p: &std::path::Path| {
        OpenOptions::new()
            .read(true)
            .custom_flags(O_NOFOLLOW)
            .open(p)
            .ok()
    };
    let lock = open(&bundle.parent()?.join("lock"))?;
    lock.try_lock_shared().ok()?;
    let mut cert_file = open(&cert)?;
    let device = u32::try_from(cert_file.metadata().ok()?.dev()).ok()?;
    if cert_file.metadata().ok()?.len() > 64 * 1024 * 1024 {
        return None;
    }
    let uuid = volume_identity(&cert_file)?;
    let mut bytes = Vec::new();
    cert_file.read_to_end(&mut bytes).ok()?;
    let (payload, expected) = bytes.split_at(bytes.len().checked_sub(32)?);
    let mut digest = [0u8; 32];
    unsafe {
        CC_SHA256(
            payload.as_ptr().cast(),
            u32::try_from(payload.len()).ok()?,
            digest.as_mut_ptr(),
        );
    }
    if expected != digest {
        return None;
    }
    let mut input = payload;
    if fixed::<8>(&mut input).ok()? != *b"ANTSTR02" || fixed::<16>(&mut input).ok()? != uuid {
        return None;
    }
    let mut entries = HashMap::new();
    while !input.is_empty() {
        let n = u32::from_le_bytes(fixed(&mut input).ok()?) as usize;
        let stream = u64::from_le_bytes(fixed(&mut input).ok()?);
        let length = u64::from_le_bytes(fixed(&mut input).ok()?);
        let oid = fixed(&mut input).ok()?;
        let cr_free = fixed::<1>(&mut input).ok()? == [1];
        let name = input.get(..n)?.to_vec();
        input = &input[n..];
        if stream == 0
            || entries
                .insert(
                    name,
                    Stamp {
                        device,
                        stream,
                        length,
                        oid,
                        cr_free,
                    },
                )
                .is_some()
        {
            return None;
        }
    }
    Some(Cache {
        entries,
        _lock: lock,
    })
}
fn matches(fd: c_int, stamp: &Stamp) -> bool {
    const COMMON: u32 = 0x8008_0002; // returned bitmap, dev_t, data generation
    const LENGTH: u32 = 0x200; // ATTR_FILE_DATALENGTH
    const STREAM: u32 = 0x100; // ATTR_CMNEXT_CLONEID
    let attrs = AttrList {
        count: 5,
        reserved: 0,
        common: COMMON,
        volume: 0,
        directory: 0,
        file: LENGTH,
        extended: STREAM,
    };
    // Darwin packs attributes on 4-byte boundaries, in group order.
    let mut data = [0u32; 12];
    if unsafe { fgetattrlist(fd, &attrs, data.as_mut_ptr().cast(), 48, 0x20) } != 0 {
        return false;
    }
    let u64_at = |i: usize| u64::from(data[i]) | (u64::from(data[i + 1]) << 32);
    data[..6] == [48, COMMON, 0, 0, LENGTH, STREAM]
        && data[6] == stamp.device
        && data[7] == 1
        && u64_at(8) == stamp.length
        && u64_at(10) == stamp.stream
}
#[no_mangle]
pub unsafe extern "C" fn anton_probe_verify(
    fd: c_int,
    path: *const c_char,
    oid: *const u8,
    eol: c_int,
) -> c_int {
    let cache = CACHE.get_or_init(|| {
        unsafe { atexit(audit) };
        cache()
    });
    CHECKS.fetch_add(1, Ordering::Relaxed);
    let Some(cache) = cache else {
        return 0;
    };
    let Some(entry) = cache
        .entries
        .get(unsafe { CStr::from_ptr(path) }.to_bytes())
    else {
        return 0;
    };
    if (eol != 0 && !entry.cr_free)
        || unsafe { std::slice::from_raw_parts(oid, 20) } != entry.oid
        || !matches(fd, entry)
    {
        return 0;
    }
    HITS.fetch_add(1, Ordering::Relaxed);
    1
}
