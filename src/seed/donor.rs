//! Best-effort Btrfs sharing from the user's checkout into the private seed.
//!
//! FIDEDUPERANGE is the content oracle. This module never copies file data or
//! metadata from the donor, so Git's freshly-created inode remains authoritative.

use anyhow::Result;
use std::path::Path;

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(super) struct ShareStats {
    pub(super) candidate_files: usize,
    pub(super) bytes_attempted: u64,
    pub(super) bytes_accepted: u64,
}

pub(super) fn share(repo: &Path, oracle: &Path, tree: &[u8]) -> Result<ShareStats> {
    linux::share(repo, oracle, tree)
}

mod linux {
    use super::*;
    use crate::linux_worker::{self, PinnedWorktree};
    use std::{
        ffi::OsStr,
        fs::File,
        os::{
            fd::AsRawFd,
            unix::{ffi::OsStrExt, fs::MetadataExt},
        },
        path::{Component, PathBuf},
        time::{Duration, Instant},
    };

    const MIN_FILE: u64 = 16 * 1024;
    const MAX_FILE: u64 = 16 * 1024 * 1024;
    const MAX_BYTES: u64 = 32 * 1024 * 1024;
    const MAX_FILES: usize = 128;
    const MAX_TREE_ROWS: usize = 2048;
    const MAX_TIME: Duration = Duration::from_millis(250);

    fn safe_relative(bytes: &[u8]) -> Option<PathBuf> {
        if bytes.is_empty() || bytes[0] == b'/' || bytes.contains(&0) {
            return None;
        }
        if bytes
            .split(|&byte| byte == b'/')
            .any(|component| matches!(component, b"" | b"." | b".." | b".git"))
        {
            return None;
        }
        let path = PathBuf::from(OsStr::from_bytes(bytes));
        if path.components().any(|part| {
            matches!(
                part,
                Component::ParentDir | Component::CurDir | Component::RootDir
            ) || part.as_os_str().as_bytes() == b".git"
        }) {
            return None;
        }
        Some(path)
    }

    fn regular_entry(row: &[u8]) -> Option<(&[u8], &[u8])> {
        let tab = row.iter().position(|&byte| byte == b'\t')?;
        let mut fields = row[..tab].split(|byte| *byte == b' ');
        let mode = fields.next()?;
        let kind = fields.next()?;
        let oid = fields.next()?;
        if fields.next().is_some()
            || kind != b"blob"
            || !matches!(mode, b"100644" | b"100755")
            || oid.is_empty()
            || !oid.iter().all(u8::is_ascii_hexdigit)
        {
            return None;
        }
        Some((mode, &row[tab + 1..]))
    }

    fn dense(file: &File, size: u64) -> bool {
        if size == 0 {
            return false;
        }
        let data = unsafe { libc::lseek(file.as_raw_fd(), 0, libc::SEEK_DATA) };
        if data != 0 {
            return false;
        }
        let hole = unsafe { libc::lseek(file.as_raw_fd(), 0, libc::SEEK_HOLE) };
        hole >= 0 && hole as u64 >= size
    }

    fn open_pair(
        source: &PinnedWorktree,
        destination: &PinnedWorktree,
        relative: &Path,
    ) -> Option<(File, File, u64)> {
        let source = source.open_file(relative).ok()??;
        let destination = destination.open_file(relative).ok()??;
        let source_meta = source.metadata().ok()?;
        let destination_meta = destination.metadata().ok()?;
        if (source_meta.dev(), source_meta.ino())
            == (destination_meta.dev(), destination_meta.ino())
            || source_meta.len() != destination_meta.len()
            || !(MIN_FILE..=MAX_FILE).contains(&source_meta.len())
            || source_meta.mode() & 0o7000 != 0
            || destination_meta.mode() & 0o7000 != 0
            || !dense(&source, source_meta.len())
            || !dense(&destination, destination_meta.len())
        {
            return None;
        }
        Some((source, destination, source_meta.len()))
    }

    pub(super) fn share(repo: &Path, oracle: &Path, tree: &[u8]) -> Result<super::ShareStats> {
        let Some(source) = linux_worker::pin_worktree(repo)? else {
            return Ok(super::ShareStats::default());
        };
        let Some(destination) = linux_worker::pin_worktree(oracle)? else {
            return Ok(super::ShareStats::default());
        };
        if !linux_worker::btrfs_pair(&source, &destination)? {
            return Ok(super::ShareStats::default());
        }

        let started = Instant::now();
        let mut considered = 0_usize;
        let mut attempted_bytes = 0_u64;
        let mut accepted_bytes = 0_u64;
        for row in tree.split(|&byte| byte == 0).take(MAX_TREE_ROWS) {
            if started.elapsed() >= MAX_TIME
                || considered >= MAX_FILES
                || attempted_bytes >= MAX_BYTES
            {
                break;
            }
            let Some((_mode, name)) = regular_entry(row) else {
                continue;
            };
            let Some(relative) = safe_relative(name) else {
                continue;
            };
            considered += 1;
            let Some((source_file, destination_file, size)) =
                open_pair(&source, &destination, &relative)
            else {
                continue;
            };
            if started.elapsed() >= MAX_TIME {
                break;
            }
            let length = size.min(MAX_BYTES - attempted_bytes);
            if length < MIN_FILE {
                break;
            }
            attempted_bytes += length;
            // The kernel atomically compares bytes and replaces only matching
            // destination extents. A mismatch or unsupported operation is a miss.
            if let Ok(accepted) = linux_worker::dedupe_file(&source_file, &destination_file, length)
            {
                accepted_bytes = accepted_bytes.saturating_add(accepted);
            }
        }
        Ok(super::ShareStats {
            candidate_files: considered,
            bytes_attempted: attempted_bytes,
            bytes_accepted: accepted_bytes,
        })
    }

    #[cfg(test)]
    mod tests {
        use super::*;
        use std::{
            fs,
            os::unix::{
                fs::symlink,
                fs::{MetadataExt, PermissionsExt},
            },
            process::Command,
        };
        use tempfile::TempDir;

        fn git(repo: &Path, args: &[&str]) -> Vec<u8> {
            let output = Command::new("git")
                .arg("-C")
                .arg(repo)
                .args(args)
                .output()
                .unwrap();
            assert!(
                output.status.success(),
                "{}",
                String::from_utf8_lossy(&output.stderr)
            );
            output.stdout
        }

        fn is_btrfs(path: &Path) -> bool {
            let Ok(path) = std::ffi::CString::new(path.as_os_str().as_bytes()) else {
                return false;
            };
            let mut stat = std::mem::MaybeUninit::<libc::statfs>::uninit();
            if unsafe { libc::statfs(path.as_ptr(), stat.as_mut_ptr()) } != 0 {
                return false;
            }
            const BTRFS_SUPER_MAGIC: libc::c_long = 0x9123_683e;
            unsafe { stat.assume_init().f_type == BTRFS_SUPER_MAGIC }
        }

        struct Fixture {
            _temp: TempDir,
            repo: PathBuf,
            oracle: PathBuf,
            tree: Vec<u8>,
            data: Vec<u8>,
        }

        fn setup() -> Option<Fixture> {
            let parent = std::env::var_os("READY_TEST_TMP").or_else(|| std::env::var_os("HOME"))?;
            let temp = tempfile::tempdir_in(parent).ok()?;
            if !is_btrfs(temp.path()) {
                eprintln!("Btrfs donor fixture skipped: non-Btrfs filesystem");
                return None;
            }
            let repo = temp.path().join("repo");
            let oracle = temp.path().join("oracle");
            fs::create_dir(&repo).unwrap();
            if crate::seed::native::create(&oracle).is_err() {
                eprintln!("Btrfs donor fixture skipped: could not create seed subvolume");
                return None;
            }
            git(&repo, &["init", "-q"]);
            let data: Vec<u8> = (0..(32 * 1024))
                .map(|index| ((index * 31 + index / 11) % 251) as u8)
                .collect();
            fs::write(repo.join("payload"), &data).unwrap();
            fs::set_permissions(repo.join("payload"), fs::Permissions::from_mode(0o644)).unwrap();
            git(&repo, &["add", "payload"]);
            git(
                &repo,
                &[
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "commit",
                    "-qm",
                    "base",
                ],
            );
            let tree = git(&repo, &["ls-tree", "-rz", "--full-tree", "HEAD"]);
            fs::write(oracle.join("payload"), &data).unwrap();
            fs::set_permissions(oracle.join("payload"), fs::Permissions::from_mode(0o600)).unwrap();
            Some(Fixture {
                _temp: temp,
                repo,
                oracle,
                tree,
                data,
            })
        }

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
        struct Map {
            start: u64,
            length: u64,
            flags: u32,
            mapped: u32,
            count: u32,
            reserved: u32,
            extents: [Extent; 8],
        }

        fn first_shared_mapping(path: &Path) -> Option<(u64, u64, u32)> {
            use std::os::unix::fs::OpenOptionsExt;
            let file = fs::OpenOptions::new()
                .read(true)
                .custom_flags(libc::O_NOATIME)
                .open(path)
                .ok()?;
            let mut map: Map = unsafe { std::mem::zeroed() };
            map.length = u64::MAX;
            map.count = map.extents.len() as u32;
            if unsafe { libc::ioctl(file.as_raw_fd(), 0xc020_660b_u64 as _, &mut map) } != 0
                || map.mapped == 0
            {
                return None;
            }
            let extent = map.extents[0];
            Some((extent.logical, extent.physical, extent.flags))
        }

        fn delete_subvolume(path: &Path) {
            crate::seed::native::discard(path).unwrap();
        }

        fn xattr(path: &Path, value: &[u8]) {
            let path = std::ffi::CString::new(path.as_os_str().as_bytes()).unwrap();
            let name = c"user.strata-donor-test";
            assert_eq!(
                unsafe {
                    libc::setxattr(
                        path.as_ptr(),
                        name.as_ptr(),
                        value.as_ptr().cast(),
                        value.len(),
                        0,
                    )
                },
                0
            );
        }

        fn read_xattr(path: &Path) -> Vec<u8> {
            let path = std::ffi::CString::new(path.as_os_str().as_bytes()).unwrap();
            let name = c"user.strata-donor-test";
            let mut value = vec![0; 64];
            let size = unsafe {
                libc::getxattr(
                    path.as_ptr(),
                    name.as_ptr(),
                    value.as_mut_ptr().cast(),
                    value.len(),
                )
            };
            assert!(size >= 0);
            value.truncate(size as usize);
            value
        }

        #[test]
        fn shares_equal_git_file_without_replacing_metadata() {
            let Some(Fixture {
                _temp,
                repo,
                oracle,
                tree,
                data,
                ..
            }) = setup()
            else {
                return;
            };
            let source = linux_worker::pin_worktree(&repo).unwrap().unwrap();
            let destination = linux_worker::pin_worktree(&oracle).unwrap().unwrap();
            assert!(linux_worker::btrfs_pair(&source, &destination).unwrap());
            xattr(&repo.join("payload"), b"donor-only");
            xattr(&oracle.join("payload"), b"private-only");
            let before = fs::metadata(oracle.join("payload")).unwrap();
            let stats = share(&repo, &oracle, &tree).unwrap();
            assert_eq!(stats.bytes_attempted, data.len() as u64);
            assert_eq!(stats.bytes_accepted, data.len() as u64);
            let after = fs::metadata(oracle.join("payload")).unwrap();
            assert_eq!(before.ino(), after.ino());
            assert_eq!(before.mode(), after.mode());
            assert_eq!(before.mtime(), after.mtime());
            assert_eq!(before.atime(), after.atime());
            assert_eq!(after.mode() & 0o777, 0o600);
            assert_eq!(read_xattr(&oracle.join("payload")), b"private-only");
            assert_eq!(fs::read(oracle.join("payload")).unwrap(), data);
            let donor = first_shared_mapping(&repo.join("payload")).unwrap();
            let target = first_shared_mapping(&oracle.join("payload")).unwrap();
            assert_eq!(donor.0, target.0);
            assert_eq!(donor.1, target.1);
            assert_ne!(donor.1, 0);
            assert_ne!(donor.2 & 0x2000, 0);
            assert_ne!(target.2 & 0x2000, 0);
            delete_subvolume(&oracle);
        }

        #[test]
        fn mismatched_dirty_source_never_changes_private_checkout() {
            let Some(Fixture {
                _temp,
                repo,
                oracle,
                tree,
                ..
            }) = setup()
            else {
                return;
            };
            let target = oracle.join("payload");
            let expected = fs::read(&target).unwrap();
            let before = fs::metadata(&target).unwrap();
            let dirty = vec![0x5a; expected.len()];
            fs::write(repo.join("payload"), &dirty).unwrap();
            let stats = share(&repo, &oracle, &tree).unwrap();
            assert_eq!(stats.bytes_attempted, expected.len() as u64);
            assert_eq!(stats.bytes_accepted, 0);
            let after = fs::metadata(&target).unwrap();
            assert_eq!(before.ino(), after.ino());
            assert_eq!(before.mode(), after.mode());
            assert_eq!(fs::read(&target).unwrap(), expected);
            assert_eq!(fs::read(repo.join("payload")).unwrap(), dirty);
            delete_subvolume(&oracle);
        }

        #[test]
        fn sparse_private_checkout_is_skipped() {
            let Some(Fixture {
                _temp,
                repo,
                oracle,
                tree,
                data,
            }) = setup()
            else {
                return;
            };
            let target = oracle.join("payload");
            fs::remove_file(&target).unwrap();
            let file = fs::File::create(&target).unwrap();
            file.set_len(data.len() as u64).unwrap();
            let before = fs::metadata(&target).unwrap();
            let stats = share(&repo, &oracle, &tree).unwrap();
            let after = fs::metadata(&target).unwrap();
            assert_eq!(stats.bytes_attempted, 0);
            assert_eq!(stats.bytes_accepted, 0);
            assert_eq!(before.ino(), after.ino());
            assert_eq!(fs::read(&target).unwrap(), vec![0; data.len()]);
            delete_subvolume(&oracle);
        }

        #[test]
        fn symlinked_parents_cannot_reach_outside_files() {
            let Some(Fixture {
                _temp: temp,
                repo,
                oracle,
                data,
                ..
            }) = setup()
            else {
                return;
            };
            let outside = temp.path().join("outside");
            fs::create_dir(&outside).unwrap();
            fs::write(outside.join("payload"), &data).unwrap();
            fs::remove_file(repo.join("payload")).unwrap();
            fs::create_dir(repo.join("nested")).unwrap();
            fs::write(repo.join("nested/payload"), &data).unwrap();
            // Reuse a Git-generated path under nested/ to exercise source resolution.
            git(&repo, &["add", "-A"]);
            git(
                &repo,
                &[
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "commit",
                    "-qm",
                    "nested",
                ],
            );
            let nested_tree = git(&repo, &["ls-tree", "-rz", "--full-tree", "HEAD"]);
            fs::remove_dir_all(repo.join("nested")).unwrap();
            symlink(&outside, repo.join("nested")).unwrap();
            let before = fs::read(outside.join("payload")).unwrap();
            share(&repo, &oracle, &nested_tree).unwrap();
            assert_eq!(fs::read(outside.join("payload")).unwrap(), before);

            // The destination parent is independently guarded by openat2 too.
            fs::remove_file(repo.join("nested")).unwrap();
            fs::create_dir(repo.join("nested")).unwrap();
            fs::write(repo.join("nested/payload"), &data).unwrap();
            fs::remove_file(oracle.join("payload")).unwrap();
            symlink(&outside, oracle.join("nested")).unwrap();
            share(&repo, &oracle, &nested_tree).unwrap();
            assert_eq!(fs::read(outside.join("payload")).unwrap(), before);
            fs::remove_file(oracle.join("nested")).unwrap();
            delete_subvolume(&oracle);
        }
    }
}
