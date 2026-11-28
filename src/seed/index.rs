//! Refresh Git's stat cache for a private, exact clone of a blank-stat index.

use sha1::Sha1;
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    ffi::OsStr,
    fs::Metadata,
    os::unix::{ffi::OsStrExt, fs::MetadataExt},
    path::Path,
};

const HEADER_LEN: usize = 12;
const STAT_LEN: usize = 40;
const MODE_OFFSET: usize = 24;
const REGULAR: u32 = 0o100644;
const EXECUTABLE: u32 = 0o100755;
const SYMLINK: u32 = 0o120000;

fn checksum(bytes: &[u8], hash_bytes: usize) -> Option<Vec<u8>> {
    match hash_bytes {
        20 => Some(Sha1::digest(bytes).to_vec()),
        32 => Some(Sha256::digest(bytes).to_vec()),
        _ => None,
    }
}

fn get_u32(data: &[u8]) -> Option<u32> {
    Some(u32::from_be_bytes(data.get(..4)?.try_into().ok()?))
}

fn safe_name(name: &[u8]) -> bool {
    name.split(|byte| *byte == b'/')
        .all(|part| !matches!(part, b"" | b"." | b"..") && !part.eq_ignore_ascii_case(b".git"))
}

fn valid_extension(bytes: &[u8]) -> bool {
    bytes.is_empty()
        || bytes
            .strip_prefix(b"TREE")
            .is_some_and(|body| get_u32(body).is_some_and(|size| body.len() - 4 == size as usize))
}

fn stat_fields(info: &Metadata, mode: u32, device: u64, marker: (i64, i64)) -> Option<[u32; 10]> {
    if !info.is_file()
        || info.dev() != device
        || info.nlink() != 1
        || (info.mode() ^ mode) & 0o100 != 0
    {
        return None;
    }
    let ctime = (info.ctime(), info.ctime_nsec());
    let mtime = (info.mtime(), info.mtime_nsec());
    if ctime.0 <= 0 || ctime.0 != mtime.0 || ctime >= marker {
        return None;
    }

    // Whole-second Git falls back to a content check when the index and
    // worktree entry share an mtime second. If the index was written in a
    // later second, publication was later too, and an edit changes ctime.
    // Nanosecond Git needs a clearly later timestamp on the same filesystem.
    // Keep same-second entries whose mtime and ctime differ on the blank path.
    if ctime.0 == marker.0 && ctime != mtime {
        return None;
    }
    if !(0..1_000_000_000).contains(&ctime.1) || !(0..1_000_000_000).contains(&mtime.1) {
        return None;
    }
    Some([
        ctime.0.try_into().ok()?,
        ctime.1.try_into().ok()?,
        mtime.0.try_into().ok()?,
        mtime.1.try_into().ok()?,
        info.dev() as u32,
        info.ino() as u32,
        mode,
        info.uid(),
        info.gid(),
        info.len().try_into().ok()?,
    ])
}

fn safe_parents<'a>(
    root: &Path,
    name: &'a [u8],
    device: u64,
    checked: &mut HashSet<&'a [u8]>,
) -> Option<()> {
    for (end, byte) in name.iter().enumerate() {
        if *byte != b'/' {
            continue;
        }
        let directory = &name[..end];
        if !checked.contains(directory) {
            let info = root
                .join(OsStr::from_bytes(directory))
                .symlink_metadata()
                .ok()?;
            if !info.is_dir() || info.dev() != device {
                return None;
            }
            checked.insert(directory);
        }
    }
    Some(())
}

/// The caller must use a blank-stat Git read-tree index and the private,
/// untouched clone of that checkout. The root already contains a freshly
/// written .git pointer. Git's index must be written after this call on the
/// same filesystem, using default ctime and stat settings, before publication.
///
/// Return None when the original index should be used as-is.
pub(super) fn refreshed(index: &[u8], root: &Path, git_hash_bytes: usize) -> Option<Vec<u8>> {
    let end = index.len().checked_sub(git_hash_bytes)?;
    let (data, trailing) = index.split_at(end);
    if data.get(..8)? != b"DIRC\0\0\0\x02" || checksum(data, git_hash_bytes)? != trailing {
        return None;
    }
    let entries = get_u32(data.get(8..)?)? as usize;
    let fixed = STAT_LEN + git_hash_bytes + 2;
    if entries > (data.len() - HEADER_LEN) / (fixed + 1) {
        return None;
    }

    let owner = unsafe { libc::geteuid() };
    let parent = root.parent()?.symlink_metadata().ok()?;
    let info = root.symlink_metadata().ok()?;
    let pointer = root.join(".git").symlink_metadata().ok()?;
    let device = info.dev();
    if !parent.is_dir()
        || parent.mode() & 0o077 != 0
        || parent.uid() != owner
        || !info.is_dir()
        || info.uid() != owner
        || !pointer.is_file()
        || pointer.uid() != owner
        || pointer.dev() != device
        || pointer.nlink() != 1
    {
        return None;
    }
    let marker = (pointer.ctime(), pointer.ctime_nsec());
    if !(1..=i64::from(u32::MAX)).contains(&marker.0) || !(0..1_000_000_000).contains(&marker.1) {
        return None;
    }

    let mut previous: &[u8] = b"";
    let mut checked_parents = HashSet::new();
    let mut offset = HEADER_LEN;
    let mut updated = None;
    for _ in 0..entries {
        let entry = data.get(offset..)?;
        let flags = usize::from(u16::from_be_bytes(
            entry.get(fixed - 2..fixed)?.try_into().ok()?,
        ));
        let name_len = entry.get(fixed..)?.iter().position(|byte| *byte == 0)?;
        if flags != name_len.min(0xfff) {
            return None;
        }
        let nul = fixed + name_len;
        let name = &entry[fixed..nul];
        let padded = (nul.checked_add(8)?) & !7;
        if name <= previous
            || !safe_name(name)
            || entry.get(nul..padded)?.iter().any(|byte| *byte != 0)
            || entry[..MODE_OFFSET].iter().any(|byte| *byte != 0)
            || entry[MODE_OFFSET + 4..STAT_LEN]
                .iter()
                .any(|byte| *byte != 0)
        {
            return None;
        }
        let mode = get_u32(&entry[MODE_OFFSET..])?;
        if !matches!(mode, REGULAR | EXECUTABLE | SYMLINK) {
            return None;
        }
        safe_parents(root, name, device, &mut checked_parents)?;
        if mode != SYMLINK {
            let info = root.join(OsStr::from_bytes(name)).symlink_metadata().ok()?;
            if let Some(fields) = stat_fields(&info, mode, device, marker) {
                let output = updated.get_or_insert_with(|| index.to_vec());
                for (index, value) in fields.into_iter().enumerate() {
                    let start = offset + 4 * index;
                    output[start..start + 4].copy_from_slice(&value.to_be_bytes());
                }
            }
        }
        offset += padded;
        previous = name;
    }

    if !valid_extension(data.get(offset..)?) {
        return None;
    }
    let mut output = updated?;
    let trailing = checksum(&output[..end], git_hash_bytes)?;
    output[end..].copy_from_slice(&trailing);
    Some(output)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        fs::{self, FileTimes, OpenOptions, Permissions},
        os::unix::fs::{symlink, PermissionsExt},
        process::Command,
        thread,
        time::{Duration, Instant, SystemTime},
    };

    fn tempdir() -> tempfile::TempDir {
        tempfile::Builder::new()
            .permissions(Permissions::from_mode(0o700))
            .tempdir()
            .unwrap()
    }

    fn git(cwd: &Path, args: &[&str], worktree: Option<(&Path, &Path)>) -> Vec<u8> {
        let mut command = Command::new("git");
        for (key, _) in std::env::vars_os() {
            if key.as_bytes().starts_with(b"GIT_") {
                command.env_remove(key);
            }
        }
        command
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .env("GIT_OPTIONAL_LOCKS", "0")
            .arg("-C")
            .arg(cwd)
            .args(args);
        if let Some((tree, index)) = worktree {
            command
                .env("GIT_WORK_TREE", tree)
                .env("GIT_INDEX_FILE", index);
        }
        let output = command.output().unwrap();
        assert!(
            output.status.success(),
            "git {args:?}: {}",
            String::from_utf8_lossy(&output.stderr)
        );
        output.stdout
    }

    fn checksum_append(mut bytes: Vec<u8>, hash: usize) -> Vec<u8> {
        bytes.extend(checksum(&bytes, hash).unwrap());
        bytes
    }

    fn fake_index(entries: &[(&[u8], u16)], extension: &[u8]) -> Vec<u8> {
        let mut bytes = b"DIRC\0\0\0\x02".to_vec();
        bytes.extend((entries.len() as u32).to_be_bytes());
        for (path, flags) in entries {
            let start = bytes.len();
            bytes.resize(start + 62, 0);
            bytes[start + 24..start + 28].copy_from_slice(&REGULAR.to_be_bytes());
            bytes[start + 40..start + 60].fill(3);
            bytes[start + 60..].copy_from_slice(&(flags | path.len() as u16).to_be_bytes());
            bytes.extend(path.iter().copied());
            bytes.resize(start + ((bytes.len() - start + 8) & !7), 0);
        }
        bytes.extend(extension);
        checksum_append(bytes, 20)
    }

    fn marker_after(root: &Path, last: (i64, i64), next_second: bool) {
        let marker = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .open(root.join(".git"))
            .unwrap();
        let deadline = Instant::now() + Duration::from_secs(3);
        loop {
            let info = marker.metadata().unwrap();
            if (info.ctime(), info.ctime_nsec()) > last && (!next_second || info.ctime() > last.0) {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "publication clock did not advance"
            );
            thread::sleep(Duration::from_millis(2));
            marker
                .set_times(FileTimes::new().set_modified(SystemTime::now()))
                .unwrap();
        }
    }

    #[test]
    fn rejects_bad_index_records_and_symlink_ancestors() {
        let parent = tempdir();
        let root = parent.path().join("tree");
        fs::create_dir(&root).unwrap();
        fs::write(root.join("a"), b"a").unwrap();
        fs::write(root.join("b"), b"b").unwrap();
        symlink(parent.path(), root.join("external")).unwrap();
        fs::write(parent.path().join("outside"), b"outside").unwrap();
        let stat = root.join("a").metadata().unwrap();
        marker_after(&root, (stat.ctime(), stat.ctime_nsec()), true);

        assert!(refreshed(&fake_index(&[(b"a", 0)], b""), &root, 20).is_some());
        for (entries, extension) in [
            (vec![(b"a".as_slice(), 0x1000)], b"".as_slice()),
            (vec![(b"a".as_slice(), 0x2000)], b"".as_slice()),
            (vec![(b"a".as_slice(), 0x4000)], b"".as_slice()),
            (vec![(b"a".as_slice(), 0x8000)], b"".as_slice()),
            (vec![(b"a".as_slice(), 0), (b"a", 0)], b"".as_slice()),
            (vec![(b"b".as_slice(), 0), (b"a", 0)], b"".as_slice()),
            (vec![(b"../outside".as_slice(), 0)], b"".as_slice()),
            (vec![(b"/outside".as_slice(), 0)], b"".as_slice()),
            (vec![(b".GIT".as_slice(), 0)], b"".as_slice()),
            (vec![(b"external/outside".as_slice(), 0)], b"".as_slice()),
            (vec![(b"a".as_slice(), 0)], b"ABCD\0\0\0\0".as_slice()),
            (vec![(b"a".as_slice(), 0)], b"TREE\0\0\0\x01".as_slice()),
        ] {
            let index = fake_index(&entries, extension);
            assert!(
                refreshed(&index, &root, 20).is_none(),
                "{entries:?} {extension:?}"
            );
        }
        let mut index = fake_index(&[(b"a", 0)], b"");
        let end = index.len() - 20;
        index[end] ^= 0xff;
        assert!(refreshed(&index, &root, 20).is_none());
        index.truncate(end);
        index[7] = 3;
        assert!(refreshed(&checksum_append(index, 20), &root, 20).is_none());
    }

    #[test]
    fn does_not_trust_stats_at_the_publication_tick() {
        let directory = tempdir();
        let file = directory.path().join("a");
        fs::write(&file, b"a").unwrap();
        let info = file.metadata().unwrap();
        assert!(stat_fields(
            &info,
            REGULAR,
            info.dev(),
            (info.ctime(), info.ctime_nsec())
        )
        .is_none());
    }

    #[test]
    fn git_reads_both_object_formats_and_detects_same_size_edits_with_restored_mtime() {
        for (format, hash, next_second) in [("sha1", 20, false), ("sha256", 32, true)] {
            let parent = tempdir();
            let repo = parent.path().join("repo");
            let root = parent.path().join("tree");
            let index = parent.path().join("index");
            fs::create_dir(&repo).unwrap();
            fs::create_dir(&root).unwrap();
            git(
                &repo,
                &["init", "-q", &format!("--object-format={format}")],
                None,
            );
            fs::create_dir(repo.join("nested")).unwrap();
            fs::write(repo.join("nested/file"), b"safe\n").unwrap();
            fs::write(repo.join("script"), b"#!/bin/sh\n").unwrap();
            fs::set_permissions(repo.join("script"), Permissions::from_mode(0o755)).unwrap();
            symlink("nested/file", repo.join("sym")).unwrap();
            git(&repo, &["add", "."], None);
            git(
                &repo,
                &[
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "commit",
                    "-qm",
                    "fixture",
                ],
                None,
            );
            let worktree = Some((root.as_path(), index.as_path()));
            git(&repo, &["read-tree", "HEAD"], worktree);
            let original = fs::read(&index).unwrap();
            let stage = git(&repo, &["ls-files", "--stage"], worktree);
            fs::create_dir(root.join("nested")).unwrap();
            let path = root.join("nested/file");
            fs::write(&path, b"safe\n").unwrap();
            let before = path.metadata().unwrap();
            fs::write(root.join("script"), b"#!/bin/sh\n").unwrap();
            fs::set_permissions(root.join("script"), Permissions::from_mode(0o755)).unwrap();
            symlink("nested/file", root.join("sym")).unwrap();
            marker_after(&root, (before.ctime(), before.ctime_nsec()), next_second);
            let updated = refreshed(&original, &root, hash).expect("eligible cloned file");
            fs::write(&index, &updated).unwrap();
            assert_eq!(git(&repo, &["ls-files", "--stage"], worktree), stage);
            let debug = git(
                &repo,
                &["ls-files", "--debug", "--", "nested/file"],
                worktree,
            );
            let debug = String::from_utf8(debug).unwrap();
            assert!(debug.contains(&format!(
                "mtime: {}:{}",
                before.mtime(),
                before.mtime_nsec()
            )));
            assert_eq!(git(&repo, &["status", "--porcelain"], worktree), b"");

            fs::write(&path, b"edit\n").unwrap();
            OpenOptions::new()
                .write(true)
                .open(&path)
                .unwrap()
                .set_times(FileTimes::new().set_modified(before.modified().unwrap()))
                .unwrap();
            assert_eq!(
                path.metadata().unwrap().modified().unwrap(),
                before.modified().unwrap()
            );
            assert_eq!(
                git(&repo, &["status", "--porcelain"], worktree),
                b" M nested/file\n"
            );
            assert_eq!(fs::read(&index).unwrap(), updated);
            let symlink_debug = git(&repo, &["ls-files", "--debug", "--", "sym"], worktree);
            assert!(String::from_utf8(symlink_debug)
                .unwrap()
                .contains("mtime: 0:0"));
        }
    }
}
