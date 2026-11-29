//! Resumable kernel-verified ranges for opt-in large Bun files.

use super::*;

pub(super) const MAX_FILE: u64 = 256 << 20;
const WINDOW: u64 = 4 << 20;
const MAX_MISSES_WITHOUT_SHARING: u8 = 4;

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

pub(super) enum Outcome {
    Complete { matched: bool },
    Pending(Progress),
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
