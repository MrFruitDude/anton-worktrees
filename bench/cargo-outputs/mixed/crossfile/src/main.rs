use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    fs::{File, OpenOptions},
    io::{self, Read},
    os::{
        fd::AsRawFd,
        unix::fs::{MetadataExt, OpenOptionsExt},
    },
    path::{Path, PathBuf},
};

const MAX_KEYS: usize = 262_144;
const MAX_LOCATIONS: usize = 4;
const MAX_CALLS: u64 = 65_536;
const MAX_RUN: u64 = 4 << 20;
const MAP_CAP: usize = 4096;
const SHARED: u32 = 0x2000;
const ENCODED: u32 = 8;
const MAP_SAFE: u32 = 1 | ENCODED | SHARED;

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct Extent {
    logical: u64,
    physical: u64,
    length: u64,
    reserved64: [u64; 2],
    flags: u32,
    reserved: [u32; 3],
}

#[repr(C)]
struct Fiemap {
    start: u64,
    length: u64,
    flags: u32,
    mapped: u32,
    capacity: u32,
    reserved: u32,
    extents: [Extent; MAP_CAP],
}

#[repr(C)]
struct Dedupe {
    src_offset: u64,
    length: u64,
    count: u16,
    reserved1: u16,
    reserved2: u32,
    dest_fd: i64,
    dest_offset: u64,
    bytes_deduped: u64,
    status: i32,
    reserved3: u32,
}

#[derive(Clone, Copy)]
struct Location {
    file: usize,
    offset: u64,
}

type Key = [u8; 16];

struct Input {
    path: PathBuf,
    basename: Vec<u8>,
    map: Vec<Extent>,
}

fn open(path: &Path, writable: bool) -> io::Result<File> {
    let file = OpenOptions::new()
        .read(true)
        .write(writable)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NOATIME)
        .open(path)?;
    let meta = file.metadata()?;
    if !meta.is_file() || meta.nlink() != 1 || meta.uid() != unsafe { libc::getuid() } {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "input must be a private owned regular file",
        ));
    }
    Ok(file)
}

fn extents(file: &File) -> Vec<Extent> {
    let mut req: Box<Fiemap> = Box::new(unsafe { std::mem::zeroed() });
    req.length = u64::MAX;
    req.capacity = MAP_CAP as u32;
    if unsafe { libc::ioctl(file.as_raw_fd(), 0xc020_660b_u32 as _, &mut *req) } != 0
        || req.mapped as usize >= MAP_CAP
    {
        return Vec::new();
    }
    req.extents[..req.mapped as usize].to_vec()
}

fn covering(map: &[Extent], offset: u64) -> Option<Extent> {
    let at = map
        .partition_point(|e| e.logical <= offset)
        .checked_sub(1)?;
    let e = map[at];
    (e.logical + e.length > offset && e.physical != 0 && e.flags & !MAP_SAFE == 0).then_some(e)
}

fn shared(src: &[Extent], dst: &[Extent], a: u64, b: u64, size: u64) -> bool {
    let mut done = 0;
    while done < size {
        let Some(s) = covering(src, a + done) else {
            return false;
        };
        let Some(d) = covering(dst, b + done) else {
            return false;
        };
        if s.flags & SHARED == 0 || d.flags & SHARED == 0 {
            return false;
        }
        let sa = a + done - s.logical;
        let da = b + done - d.logical;
        if s.flags & ENCODED != 0 || d.flags & ENCODED != 0 {
            // The encoded address does not describe a decoded slice. An
            // exact matching window can skip only a complete encoded extent.
            if sa != 0
                || da != 0
                || s.length != d.length
                || size - done < s.length
                || s.flags & ENCODED != d.flags & ENCODED
                || s.physical != d.physical
            {
                return false;
            }
        } else if s.physical + sa != d.physical + da {
            return false;
        }
        done += (s.length - sa).min(d.length - da).min(size - done);
    }
    true
}

fn submit(src: &File, dst: &File, a: u64, b: u64, length: u64) -> (i32, u64) {
    let mut req = Dedupe {
        src_offset: a,
        length,
        count: 1,
        reserved1: 0,
        reserved2: 0,
        dest_fd: dst.as_raw_fd().into(),
        dest_offset: b,
        bytes_deduped: 0,
        status: 0,
        reserved3: 0,
    };
    if unsafe { libc::ioctl(src.as_raw_fd(), 0xc018_9436_u32 as _, &mut req) } != 0 {
        return (
            -io::Error::last_os_error()
                .raw_os_error()
                .unwrap_or(libc::EIO),
            0,
        );
    }
    (req.status, req.bytes_deduped)
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args().skip(1);
    let manifest = args.next().ok_or("expected list of artifact paths")?;
    let chunk: u64 = args.next().ok_or("expected aligned chunk bytes")?.parse()?;
    if !matches!(chunk, 16_384 | 65_536 | 131_072) || args.next().is_some() {
        return Err("expected manifest and a 16, 64 or 128 KiB chunk size".into());
    }
    let paths: Vec<PathBuf> = serde_json::from_reader(File::open(manifest)?)?;
    let mut inputs: Vec<Input> = paths
        .into_iter()
        .map(|path| {
            let basename = path.file_name().unwrap().as_encoded_bytes().to_vec();
            Input {
                path,
                basename,
                map: Vec::new(),
            }
        })
        .collect();
    let mut buf = vec![0_u8; chunk as usize];
    let mut index: HashMap<Key, Vec<Location>> = HashMap::new();
    let mut read_bytes = 0;
    let mut matched = 0;
    let mut submitted = 0;
    let mut accepted = 0;
    let mut tiny_matched = 0;
    let mut already_shared = 0;
    let mut calls = 0;
    let mut matched_files = 0;
    let mut skipped_calls_at_cap = 0;
    let mut map_bytes = 0_usize;
    let mut indexed_locations = 0;
    let mut status = std::collections::BTreeMap::new();
    for id in 0..inputs.len() {
        let mut dest = open(&inputs[id].path, true)?;
        let entries = (dest.metadata()?.len() / chunk) as usize;
        let mut keys = Vec::with_capacity(entries);
        let mut candidates = Vec::with_capacity(entries);
        let mut prior: Option<Location> = None;
        for j in 0..entries {
            dest.read_exact(&mut buf)?;
            read_bytes += chunk;
            let digest = Sha256::digest(&buf);
            let key: Key = digest[..16].try_into().unwrap();
            let selected = index.get(&key).and_then(|list| {
                list.iter()
                    .copied()
                    .find(|item| {
                        prior
                            .is_some_and(|p| item.file == p.file && item.offset == p.offset + chunk)
                    })
                    .or_else(|| {
                        list.iter()
                            .copied()
                            .find(|item| inputs[item.file].basename != inputs[id].basename)
                    })
            });
            matched += if selected.is_some() { chunk } else { 0 };
            keys.push(key);
            candidates.push(selected);
            prior = selected;
            debug_assert_eq!(keys.len(), j + 1);
        }
        let mut map = extents(&dest);
        let mut changed = false;
        let mut at = 0;
        while at < entries {
            let Some(donor) = candidates[at] else {
                at += 1;
                continue;
            };
            let mut run = 1;
            while at + run < entries
                && ((run + 1) as u64) * chunk <= MAX_RUN
                && candidates[at + run].is_some_and(|n| {
                    n.file == donor.file && n.offset == donor.offset + run as u64 * chunk
                })
            {
                run += 1;
            }
            let length = run as u64 * chunk;
            let offset = at as u64 * chunk;
            at += run;
            if length < 128 << 10 {
                tiny_matched += length;
                continue;
            }
            if shared(&inputs[donor.file].map, &map, donor.offset, offset, length) {
                already_shared += length;
                continue;
            }
            if calls == MAX_CALLS {
                skipped_calls_at_cap += 1;
                continue;
            }
            let source = open(&inputs[donor.file].path, false)?;
            calls += 1;
            submitted += length;
            let (result, actual) = submit(&source, &dest, donor.offset, offset, length);
            *status.entry(result).or_insert(0_u64) += 1;
            if result == 0 {
                accepted += actual.min(length);
                changed |= actual != 0;
            }
        }
        if changed {
            matched_files += 1;
            map = extents(&dest);
        }
        if map_bytes + map.len() * std::mem::size_of::<Extent>() <= 64 << 20 {
            map_bytes += map.len() * std::mem::size_of::<Extent>();
            inputs[id].map = map;
        }
        for (j, key) in keys.into_iter().enumerate() {
            if index.len() >= MAX_KEYS && !index.contains_key(&key) {
                continue;
            }
            let locations = index.entry(key).or_default();
            if locations.len() < MAX_LOCATIONS
                && locations
                    .iter()
                    .all(|l| inputs[l.file].basename != inputs[id].basename)
            {
                locations.push(Location {
                    file: id,
                    offset: j as u64 * chunk,
                });
                indexed_locations += 1;
            }
        }
    }
    println!(
        "{}",
        json!({
            "files": inputs.len(), "chunk": chunk, "min_run": 128 << 10,
            "max_run": MAX_RUN, "read_hash_bytes": read_bytes, "candidate_bytes": matched,
            "too_short_bytes": tiny_matched, "already_shared_bytes": already_shared,
            "bytes_submitted": submitted, "bytes_accepted": accepted, "ioctls": calls,
            "status": status, "files_with_kernel_acceptance": matched_files,
            "hash_keys": index.len(), "index_locations": indexed_locations, "fiemap_bytes": map_bytes,
            "ioctls_skipped_at_cap": skipped_calls_at_cap
        })
    );
    Ok(())
}
