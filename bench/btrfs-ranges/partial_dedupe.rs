//! Bounded Linux FIDEDUPERANGE probe for same-path, same-size worktree files.
//! It only changes Btrfs extent sharing. It never replaces a path or writes bytes.
use std::env;
use std::fs::{File, OpenOptions};
use std::io;
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

// _IOWR encodes the fixed flexible-array header (24 bytes), not the
// one-destination allocation containing its first 32-byte info element.
const FIDEDUPERANGE: usize = 0xC018_9436;
const DIFFERS: i32 = 1;
const O_NOFOLLOW: i32 = 0x2_0000;
const O_CLOEXEC: i32 = 0x8_0000;

#[repr(C)]
#[derive(Default)]
struct DedupeInfo {
    dest_fd: i64,
    dest_offset: u64,
    bytes_deduped: u64,
    status: i32,
    reserved: u32,
}

#[repr(C)]
struct DedupeRange {
    src_offset: u64,
    src_length: u64,
    dest_count: u16,
    reserved1: u16,
    reserved2: u32,
    info: DedupeInfo,
}

unsafe extern "C" {
    fn ioctl(fd: i32, request: usize, ...) -> i32;
}

#[derive(Default)]
struct Stats {
    candidates: u64,
    ioctl_calls: u64,
    submitted_bytes: u64,
    accepted_bytes: u64,
    differs: u64,
    different_leaf_ranges: u64,
    error_ranges: u64,
    max_depth: u32,
    sampled_blocks: u64,
    early_bailed_targets: u64,
    candidate_start_accepted: u64,
    candidate_start_leaves: u64,
    early_stop: bool,
}

fn open_regular(path: &Path) -> io::Result<File> {
    OpenOptions::new()
        .read(true)
        .custom_flags(O_NOFOLLOW | O_CLOEXEC)
        .open(path)
}

fn ioctl_range(src: &File, dst: &File, offset: u64, length: u64) -> io::Result<(i32, u64)> {
    let mut request = DedupeRange {
        src_offset: offset,
        src_length: length,
        dest_count: 1,
        reserved1: 0,
        reserved2: 0,
        info: DedupeInfo {
            dest_fd: i64::from(dst.as_raw_fd()),
            dest_offset: offset,
            bytes_deduped: 0,
            status: 0,
            reserved: 0,
        },
    };
    // SAFETY: request has the kernel ABI layout for one destination entry.
    let rc = unsafe { ioctl(src.as_raw_fd(), FIDEDUPERANGE, &mut request as *mut DedupeRange) };
    if rc < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok((request.info.status, request.info.bytes_deduped))
}

fn submit(
    src: &File,
    dst: &File,
    offset: u64,
    length: u64,
    block: u64,
    mode: &str,
    depth: u32,
    deadline: Instant,
    max_calls: u64,
    stats: &mut Stats,
) -> io::Result<()> {
    if stats.early_stop { return Ok(()); }
    if length == 0 {
        return Ok(());
    }
    if Instant::now() > deadline {
        return Err(io::Error::new(io::ErrorKind::TimedOut, "time budget exhausted"));
    }
    if stats.ioctl_calls >= max_calls {
        return Err(io::Error::new(io::ErrorKind::Other, "ioctl call budget exhausted"));
    }
    stats.max_depth = stats.max_depth.max(depth);
    stats.ioctl_calls += 1;
    stats.submitted_bytes = stats.submitted_bytes.saturating_add(length);
    let (status, bytes) = ioctl_range(src, dst, offset, length)?;
    if status == 0 {
        stats.accepted_bytes = stats.accepted_bytes.saturating_add(bytes);
        if bytes < length {
            // Filesystems may silently bound one request. Resume at the next
            // block only when the returned count can be aligned safely.
            let advanced = bytes - (bytes % block);
            if advanced == 0 {
                return Err(io::Error::new(io::ErrorKind::Other,
                    format!("short successful range: requested {length}, accepted {bytes}")));
            }
            submit(src, dst, offset + advanced, length - advanced, block, mode,
                   depth + 1, deadline, max_calls, stats)?;
        }
        return Ok(());
    }
    if status < 0 {
        stats.error_ranges += 1;
        return Err(io::Error::from_raw_os_error(-status));
    }
    if status != DIFFERS {
        stats.error_ranges += 1;
        return Err(io::Error::new(io::ErrorKind::Other,
            format!("unexpected dedupe status {status}")));
    }
    stats.differs += 1;
    if mode == "page" {
        stats.different_leaf_ranges += 1;
        return Ok(());
    }
    if length <= block {
        stats.different_leaf_ranges += 1;
        if mode == "bailout"
            && stats.different_leaf_ranges - stats.candidate_start_leaves >= 32
            && stats.accepted_bytes == stats.candidate_start_accepted
        {
            stats.early_stop = true;
        }
        return Ok(());
    }
    let left = ((length / 2) / block) * block;
    if left == 0 || left >= length {
        stats.different_leaf_ranges += 1;
        return Ok(());
    }
    submit(src, dst, offset, left, block, mode, depth + 1,
           deadline, max_calls, stats)?;
    submit(src, dst, offset + left, length - left, block, mode, depth + 1,
           deadline, max_calls, stats)
}

fn json_string(s: &str) -> String {
    s.chars().flat_map(char::escape_default).collect()
}

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = env::args_os().skip(1);
    let mode = args.next().and_then(|v| v.into_string().ok()).ok_or("mode required")?;
    if mode != "split" && mode != "page" && mode != "adaptive" && mode != "bailout" {
        return Err("mode must be split, page, adaptive, or bailout".into());
    }
    let block = args.next().and_then(|v| v.into_string().ok())
        .ok_or("block size required")?.parse::<u64>()?;
    if block < 512 || !block.is_power_of_two() {
        return Err("block size must be a power of two and at least 512".into());
    }
    let donor_path = PathBuf::from(args.next().ok_or("donor path required")?);
    let target_paths: Vec<PathBuf> = args.map(PathBuf::from).collect();
    if target_paths.is_empty() {
        return Err("at least one target path required".into());
    }
    let donor = open_regular(&donor_path)?;
    let donor_meta = donor.metadata()?;
    if !donor_meta.is_file() || donor_meta.nlink() == 0 {
        return Err("donor must be a regular file".into());
    }
    let donor_size = donor_meta.len();
    let deadline = Instant::now() + Duration::from_secs(300);
    let max_calls = 1_000_000u64;
    let start = Instant::now();
    let mut stats = Stats::default();
    let mut rows = Vec::new();
    for target_path in target_paths {
        let target = open_regular(&target_path)?;
        let meta = target.metadata()?;
        if !meta.is_file() {
            return Err(format!("candidate is not a regular file: {}", target_path.display()).into());
        }
        if meta.dev() != donor_meta.dev() {
            return Err(format!("candidate is on a different device: {}", target_path.display()).into());
        }
        if target_path.file_name() != donor_path.file_name() {
            return Err(format!("candidate path basename mismatch: {}", target_path.display()).into());
        }
        stats.candidates += 1;
        // Different revisions often change serialized manifests' final length.
        // Compare only the common block-aligned prefix; preserve each tail.
        let common_len = donor_size.min(meta.len());
        let scan_size = common_len - (common_len % block);
        let first_call = stats.ioctl_calls;
        stats.candidate_start_accepted = stats.accepted_bytes;
        stats.candidate_start_leaves = stats.different_leaf_ranges;
        if scan_size > 0 {
            if mode == "page" {
                let mut offset = 0;
                while offset < scan_size {
                    submit(&donor, &target, offset, block, block, &mode, 0,
                           deadline, max_calls, &mut stats)?;
                    offset += block;
                }
            } else if mode == "adaptive" {
                // Sample 32 evenly spaced blocks first. On large files, no
                // matching sample means we skip the rest of this candidate.
                // This is an opportunistic false-negative tradeoff: bytes are
                // never changed, and small files (<=32 blocks) are fully read.
                let blocks = scan_size / block;
                let samples = blocks.min(32);
                let mut offsets = Vec::with_capacity(samples as usize);
                for i in 0..samples {
                    let offset = (((2 * i + 1) * blocks) / (2 * samples)) * block;
                    if offsets.last().copied() != Some(offset) { offsets.push(offset); }
                }
                let before = stats.accepted_bytes;
                for &offset in &offsets {
                    stats.sampled_blocks += 1;
                    submit(&donor, &target, offset, block, block, &mode, 0,
                           deadline, max_calls, &mut stats)?;
                }
                if stats.accepted_bytes == before && blocks > samples {
                    stats.early_bailed_targets += 1;
                } else {
                    let mut cursor = 0;
                    for offset in offsets {
                        if offset > cursor {
                            submit(&donor, &target, cursor, offset - cursor, block, &mode, 0,
                                   deadline, max_calls, &mut stats)?;
                        }
                        cursor = offset + block;
                    }
                    if cursor < scan_size {
                        submit(&donor, &target, cursor, scan_size - cursor, block, &mode, 0,
                               deadline, max_calls, &mut stats)?;
                    }
                }
            } else {
                submit(&donor, &target, 0, scan_size, block, &mode, 0,
                       deadline, max_calls, &mut stats)?;
            }
        }
        if stats.early_stop {
            stats.early_bailed_targets += 1;
            stats.early_stop = false;
        }
        rows.push((target_path, meta.ino(), meta.len(), stats.ioctl_calls - first_call));
    }
    let elapsed = start.elapsed().as_secs_f64();
    let tail = donor_size % block;
    println!("{{\"mode\":\"{}\",\"block_size\":{},\"donor_bytes\":{},\"donor_tail_bytes_unchecked\":{},\"candidates\":{},\"ioctl_calls\":{},\"bytes_submitted\":{},\"bytes_accepted\":{},\"differs\":{},\"different_leaf_ranges\":{},\"sampled_blocks\":{},\"early_bailed_targets\":{},\"max_depth\":{},\"elapsed_seconds\":{:.9},\"targets\":[{}]}}",
        mode, block, donor_size, tail, stats.candidates, stats.ioctl_calls,
        stats.submitted_bytes, stats.accepted_bytes, stats.differs,
        stats.different_leaf_ranges, stats.sampled_blocks, stats.early_bailed_targets, stats.max_depth, elapsed,
        rows.iter().map(|(path, ino, size, calls)| format!(
            "{{\"name\":\"{}\",\"inode\":{},\"bytes\":{},\"calls\":{}}}",
            json_string(&path.file_name().unwrap_or_default().to_string_lossy()), ino, size, calls))
            .collect::<Vec<_>>().join(","));
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("partial-dedupe: {error}");
        std::process::exit(1);
    }
}
