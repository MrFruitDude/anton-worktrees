//! Resumable kernel-verified ranges for large dependency files in the opt-in Btrfs scans.

use super::*;

pub(super) const MAX_FILE: u64 = 256 << 20;
const WINDOW: u64 = 4 << 20;
const MAX_MISSES_WITHOUT_SHARING: u8 = 4;

#[derive(Clone, Copy)]
pub(super) enum Policy {
    Eager,
    Resident { page_size: Option<u64> },
}

impl Policy {
    pub(super) fn resident() -> Self {
        let page_size = unsafe { libc::sysconf(libc::_SC_PAGESIZE) };
        Self::Resident {
            page_size: u64::try_from(page_size).ok().filter(|&size| size != 0),
        }
    }
}

// libc does not expose this syscall number on all Linux targets. Use the
// known native 64-bit ABIs and defer cache-dependent work elsewhere.
#[cfg(all(
    target_pointer_width = "64",
    any(target_arch = "x86_64", target_arch = "aarch64")
))]
fn cached_pages(file: &File, offset: u64, length: u64) -> Option<u64> {
    const SYS_CACHESTAT: libc::c_long = 451;
    let range = [offset, length];
    let mut stats = [0_u64; 5];
    let result = unsafe {
        libc::syscall(
            SYS_CACHESTAT,
            file.as_raw_fd(),
            range.as_ptr(),
            stats.as_mut_ptr(),
            0_u32,
        )
    };
    (result == 0).then_some(stats[0])
}

#[cfg(not(all(
    target_pointer_width = "64",
    any(target_arch = "x86_64", target_arch = "aarch64")
)))]
fn cached_pages(_file: &File, _offset: u64, _length: u64) -> Option<u64> {
    None
}

#[derive(Deserialize, Serialize)]
pub(super) struct Progress {
    pub(super) path_hash: [u8; 32],
    pub(super) donor: Vec<u8>,
    pub(super) name: Vec<u8>,
    stamp: [u8; 32],
    offset: u64,
    matched: bool,
    misses: u8,
}

fn same_file(data: &Metadata, original: &str) -> bool {
    data.is_file()
        && data.uid() == uid()
        && data.nlink() == 1
        && data.mode() & 0o7000 == 0
        && identity(data) == original
}

fn span(offset: u64, size: u64, limit: u64, block: u64) -> u64 {
    let remaining = size - offset;
    if remaining <= limit {
        remaining
    } else {
        limit / block * block
    }
}

// A bounded FIEMAP request may contain the ends of extents outside this
// window. Only complete dense coverage can skip any submitted bytes.
struct Window {
    offset: u64,
    length: u64,
    size: u64,
    block: u64,
}

enum CacheState {
    Resident,
    Cold { destination_empty: bool },
}

impl Window {
    fn cache_state(&self, source: &File, destination: &File, page_size: u64) -> Option<CacheState> {
        let pages = (self.offset % page_size + self.length).div_ceil(page_size);
        let source = cached_pages(source, self.offset, self.length)?;
        let destination = cached_pages(destination, self.offset, self.length)?;
        Some(if source == pages && destination == pages {
            CacheState::Resident
        } else {
            CacheState::Cold {
                destination_empty: destination == 0,
            }
        })
    }

    fn mappings(&self, file: &File) -> Option<Vec<Mapping>> {
        mapped_range(file, self.size, self.offset, self.length, true)
    }

    fn ordinary_shared(&self, source: &[Mapping], dest: &[Mapping]) -> bool {
        !source.iter().chain(dest).any(|mapping| mapping.encoded())
            && linear_shared_ranges(source, dest, self.size, self.block)
                .into_iter()
                .any(|(offset, length)| {
                    offset <= self.offset && offset + length >= self.offset + self.length
                })
    }

    fn encoded_stamp(
        &self,
        pair: &[u8; 32],
        source: &[Mapping],
        dest: &[Mapping],
    ) -> Option<[u8; 32]> {
        // Encoded physical addresses alone do not identify a decoded slice.
        // This snapshot is usable only after this window's kernel equality
        // check, with the same boot, files, offsets and post-check mappings.
        if source != dest
            || !source.iter().any(|map| map.encoded())
            || !source.iter().all(|map| map.shared())
        {
            return None;
        }
        let mut hash = Sha256::new();
        hash.update(pair);
        hash.update(self.offset.to_le_bytes());
        hash.update(self.length.to_le_bytes());
        for map in source {
            hash.update(map.logical.to_le_bytes());
            hash.update(map.physical.to_le_bytes());
            hash.update(map.raw_length.to_le_bytes());
            hash.update(map.flags.to_le_bytes());
        }
        Some(hash.finalize().into())
    }
}

pub(super) enum Outcome {
    Complete { matched: bool },
    Pending(Progress),
    DestinationCold,
}

pub(super) struct Pair<'a> {
    pub(super) source: &'a Root,
    pub(super) destination: &'a Root,
    pub(super) path: &'a Path,
    pub(super) path_hash: [u8; 32],
    pub(super) boot_id: &'a str,
    pub(super) observed_destination: &'a Metadata,
}

impl Pair<'_> {
    pub(super) fn process(
        &self,
        budget: Budget,
        prior: Option<Progress>,
        report: &mut Report,
        memo: &PairMemo<'_>,
    ) -> Result<Outcome> {
        let declined = Outcome::Complete { matched: false };
        let Some(src) = open_workfile(&self.source.directory, &self.source.stamp, self.path)?
        else {
            return Ok(declined);
        };
        let Some(dst) = open_workfile(
            &self.destination.directory,
            &self.destination.stamp,
            self.path,
        )?
        else {
            return Ok(declined);
        };
        let src_data = src.metadata()?;
        let dst_data = dst.metadata()?;
        let size = self.observed_destination.size();
        if src_data.dev() != dst_data.dev()
            || src_data.ino() == dst_data.ino()
            || src_data.len() != size
            || dst_data.len() != size
        {
            return Ok(declined);
        }
        let src_id = identity(&src_data);
        let dst_id = identity(self.observed_destination);
        let still_eligible = || -> io::Result<bool> {
            Ok(same_file(&src.metadata()?, &src_id) && same_file(&dst.metadata()?, &dst_id))
        };
        let stamp = pair_digest(
            self.boot_id,
            &self.source.stamp,
            &self.destination.stamp,
            &src_id,
            &dst_id,
        );
        let block = budget.block;
        let mut progress = if let Some(prior) = prior {
            if prior.stamp != stamp
                || prior.offset >= size
                || prior.offset % block != 0
                || prior.misses >= MAX_MISSES_WITHOUT_SHARING
            {
                // A changing pair yields its turn. A later sweep may retry
                // it from zero without blocking other entries this sweep.
                report.large_invalidated_pairs += 1;
                return Ok(declined);
            }
            prior
        } else {
            Progress {
                path_hash: self.path_hash,
                donor: self.source.admin_key.clone(),
                name: self
                    .path
                    .file_name()
                    .expect("workfile basename")
                    .as_bytes()
                    .to_vec(),
                stamp,
                offset: 0,
                matched: false,
                misses: 0,
            }
        };

        // A partially warm destination can have many empty windows. Limit
        // whole-file probes to one per donor attempt in this pass.
        let mut probed_destination = false;
        while progress.offset < size {
            if !still_eligible()? {
                report.large_invalidated_pairs += 1;
                return Ok(declined);
            }
            let room = budget.bytes - report.bytes_used();
            let length = span(progress.offset, size, room.min(WINDOW.max(block)), block);
            if length == 0 {
                return Ok(Outcome::Pending(progress));
            }
            let window = Window {
                offset: progress.offset,
                length,
                size,
                block,
            };
            let source_map = window.mappings(&src);
            let dest_map = window.mappings(&dst);
            let slot = memo.window_slot(progress.offset, length);
            if let (Some(a), Some(b)) = (&source_map, &dest_map) {
                if window.ordinary_shared(a, b) && still_eligible()? {
                    report.bytes_skipped_mapped_shared += length;
                    progress.matched = true;
                    progress.offset += length;
                    continue;
                }
                if let Some(pair) = window.encoded_stamp(&stamp, a, b) {
                    if memo.contains(&slot, &pair)? && still_eligible()? {
                        memo.remember(&slot, &pair)?;
                        report.bytes_skipped_verified_pair += length;
                        progress.matched = true;
                        progress.offset += length;
                        continue;
                    }
                }
            }
            if let Policy::Resident { page_size } = budget.large_policy {
                // Query last so the residency snapshot is as close as possible
                // to the kernel comparison. It does not pin the pages.
                match page_size.and_then(|size| window.cache_state(&src, &dst, size)) {
                    Some(CacheState::Resident) => {}
                    Some(CacheState::Cold { destination_empty }) => {
                        if destination_empty && !probed_destination {
                            probed_destination = true;
                            if cached_pages(&dst, 0, size) == Some(0) {
                                report.large_files_deferred_cold += 1;
                                report.large_file_bytes_deferred_cold += size;
                                return Ok(Outcome::DestinationCold);
                            }
                        }
                        report.large_bytes_skipped_cold += length;
                        progress.offset += length;
                        continue;
                    }
                    None => {
                        report.large_bytes_deferred_cache_probe += length;
                        progress.offset += length;
                        continue;
                    }
                }
            }
            report.ioctl_calls += 1;
            report.large_max_window_bytes = report.large_max_window_bytes.max(length);
            report.bytes_submitted += length;
            // Each range is independently atomic under the kernel's locks.
            match dedupe_outcome(&src, &dst, progress.offset, length)? {
                DedupeOutcome::Accepted(accepted) => {
                    report.bytes_accepted += accepted;
                    progress.matched |= accepted != 0;
                    if accepted != length {
                        report.large_unavailable_ranges += 1;
                        return Ok(declined);
                    }
                    if source_map
                        .as_ref()
                        .is_none_or(|maps| maps.iter().any(|map| map.encoded()))
                    {
                        if let (Some(a), Some(b)) = (window.mappings(&src), window.mappings(&dst)) {
                            if let Some(pair) = window.encoded_stamp(&stamp, &a, &b) {
                                if still_eligible()? {
                                    memo.remember(&slot, &pair)?;
                                }
                            }
                        }
                    }
                }
                DedupeOutcome::Differs => {
                    report.large_different_ranges += 1;
                    if !progress.matched {
                        progress.misses += 1;
                        if progress.misses == MAX_MISSES_WITHOUT_SHARING {
                            break;
                        }
                    }
                }
                DedupeOutcome::Unavailable => {
                    report.large_unavailable_ranges += 1;
                    return Ok(declined);
                }
            }
            progress.offset += length;
        }
        Ok(Outcome::Complete {
            matched: progress.matched,
        })
    }
}
