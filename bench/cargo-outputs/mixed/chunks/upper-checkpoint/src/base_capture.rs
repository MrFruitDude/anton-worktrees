//! Capture ANTMETA1 attributes from the original, quiescent Cargo worktrees.
use super::{archive::Item, bound_archive, hex};
use anyhow::{bail, ensure, Context, Result};
use rustix::fs::{open, openat, Mode, OFlags};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs::{self, File, Metadata},
    io::{Read, Write},
    os::fd::AsRawFd,
    os::unix::fs::MetadataExt,
    path::Path,
};

fn input_flags(directory: bool) -> OFlags {
    let flags =
        OFlags::RDONLY | OFlags::CLOEXEC | OFlags::NOFOLLOW | OFlags::NOATIME | OFlags::NONBLOCK;
    if directory {
        flags | OFlags::DIRECTORY
    } else {
        flags
    }
}

#[derive(PartialEq)]
struct State {
    device: u64,
    inode: u64,
    mode: u32,
    uid: u32,
    gid: u32,
    links: u64,
    size: u64,
    modified: (i64, i64),
    changed: (i64, i64),
}

impl From<Metadata> for State {
    fn from(m: Metadata) -> Self {
        Self {
            device: m.dev(),
            inode: m.ino(),
            mode: m.mode(),
            uid: m.uid(),
            gid: m.gid(),
            links: m.nlink(),
            size: m.len(),
            modified: (m.mtime(), m.mtime_nsec()),
            changed: (m.ctime(), m.ctime_nsec()),
        }
    }
}

impl State {
    fn capture(file: &File, directory: bool) -> Result<Self> {
        let m = file.metadata()?;
        ensure!(
            if directory {
                m.is_dir()
            } else {
                m.is_file() && m.nlink() == 1
            },
            "expected a directory or an independently linked regular file"
        );
        ensure!(
            m.uid() == unsafe { libc::geteuid() } && m.gid() == unsafe { libc::getegid() },
            "unsupported owner or group"
        );
        ensure!(m.mode() & 0o7000 == 0, "special mode bits");
        let count = unsafe { libc::flistxattr(file.as_raw_fd(), std::ptr::null_mut(), 0) };
        if count < 0 {
            return Err(std::io::Error::last_os_error()).context("listing extended attributes");
        }
        ensure!(
            count == 0,
            "extended attributes or ACLs require native retention"
        );
        Ok(m.into())
    }

    fn append(&self, bytes: &mut Vec<u8>) -> Result<()> {
        let (sec, nsec) = self.modified;
        ensure!(
            (0..1_000_000_000).contains(&nsec) && sec >= 0,
            "unsupported time"
        );
        let ns = sec
            .checked_mul(1_000_000_000)
            .and_then(|base| base.checked_add(nsec))
            .context("mtime outside supported interval")?;
        bytes.extend_from_slice(&((self.mode & 0o777) as u16).to_le_bytes());
        bytes.extend_from_slice(&ns.to_le_bytes());
        Ok(())
    }
}

fn split_path(item: &str, size: usize) -> Result<Vec<&str>> {
    let parts: Vec<_> = item.split('/').collect();
    ensure!(
        item.len() <= 4096
            && parts
                .iter()
                .all(|p| !p.is_empty() && *p != "." && *p != ".."),
        "invalid archive path"
    );
    let supported = matches!(
        parts.as_slice(),
        [_, "target", "debug" | "release", "deps", _]
            | [_, "target", "debug" | "release", "build", _, _, "out", _]
    );
    ensure!(
        supported
            && (item.ends_with(".rlib") || item.ends_with(".rmeta"))
            && (64 << 10..=256 << 20).contains(&size),
        "entry outside the selected Cargo artifact layout"
    );
    Ok(parts)
}

fn file_digest(file: &mut File, mut remaining: usize, buffer: &mut [u8]) -> Result<String> {
    let mut hash = Sha256::new();
    while remaining > 0 {
        let size = remaining.min(buffer.len());
        file.read_exact(&mut buffer[..size])?;
        hash.update(&buffer[..size]);
        remaining -= size;
    }
    Ok(format!("{:x}", hash.finalize()))
}

#[derive(Default)]
struct Directory<'a> {
    children: BTreeMap<&'a str, Directory<'a>>,
    items: BTreeMap<&'a str, &'a Item>,
}

impl Directory<'_> {
    fn capture(
        &self,
        name: &str,
        dir: &File,
        directories: &mut BTreeMap<String, State>,
        files: &mut BTreeMap<String, State>,
        buffer: &mut [u8],
    ) -> Result<()> {
        let before = State::capture(dir, true)?;
        for (&child, item) in &self.items {
            let mut file = File::from(openat(dir, child, input_flags(false), Mode::empty())?);
            let state = State::capture(&file, false)?;
            ensure!(
                state.size == item.bytes as u64
                    && file_digest(&mut file, item.bytes, buffer)? == item.sha256,
                "source bytes differ from archive at {}",
                item.path
            );
            ensure!(
                State::from(file.metadata()?) == state,
                "file changed while hashing: {}",
                item.path
            );
            files.insert(item.path.clone(), state);
        }
        for (&child, plan) in &self.children {
            let child_dir = File::from(openat(dir, child, input_flags(true), Mode::empty())?);
            plan.capture(
                &format!("{name}/{child}"),
                &child_dir,
                directories,
                files,
                buffer,
            )?;
        }
        ensure!(
            before == State::from(dir.metadata()?),
            "source directory changed: {name}"
        );
        directories.insert(name.to_owned(), before);
        Ok(())
    }
}

pub(super) fn run(archive: &Path, destination: &Path, sources: &[String]) -> Result<()> {
    ensure!(
        (1..=100).contains(&sources.len()),
        "expected 1 to 100 worktree roots in archive order"
    );
    let (archive_hash, reader) = bound_archive(archive)?;
    let mut roots = BTreeMap::<String, Directory<'_>>::new();
    for (i, _) in sources.iter().enumerate() {
        roots.insert(format!("tree-{i:02}"), Directory::default());
    }
    for item in &reader.index.items {
        let parts = split_path(&item.path, item.bytes)?;
        let mut directory = roots
            .get_mut(parts[0])
            .context("archive tree has no matching source root")?;
        let (name, ancestors) = parts[1..]
            .split_last()
            .context("missing archive file name")?;
        for &component in ancestors {
            directory = directory.children.entry(component).or_default();
        }
        ensure!(
            directory.items.insert(name, item).is_none(),
            "duplicate file path"
        );
    }
    let parent = destination
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let dest_parent = fs::canonicalize(parent)?;
    let mut directories = BTreeMap::new();
    let mut files = BTreeMap::new();
    let mut buffer = vec![0; 256 << 10];
    // Walk each directory through its descriptor once. Only one branch stays open.
    for ((name, plan), path) in roots.iter().zip(sources) {
        ensure!(
            !plan.children.is_empty(),
            "source root has no archived files: {name}"
        );
        ensure!(
            !dest_parent.starts_with(fs::canonicalize(path)?),
            "write the sidecar outside the source worktrees"
        );
        let dir = File::from(open(path.as_str(), input_flags(true), Mode::empty())?);
        plan.capture(name, &dir, &mut directories, &mut files, &mut buffer)?;
    }
    if directories.len() + files.len() > 100_000 {
        bail!("metadata entry limit exceeded");
    }

    let mut bytes = b"ANTMETA1".to_vec();
    bytes.extend_from_slice(&(directories.len() as u32).to_le_bytes());
    bytes.extend_from_slice(&(files.len() as u32).to_le_bytes());
    bytes.extend_from_slice(&unsafe { libc::geteuid() }.to_le_bytes());
    bytes.extend_from_slice(&unsafe { libc::getegid() }.to_le_bytes());
    bytes.extend_from_slice(&archive_hash);
    for state in directories.values().chain(files.values()) {
        state.append(&mut bytes)?;
    }
    bytes.extend_from_slice(&Sha256::digest(&bytes));
    let mut temp = tempfile::NamedTempFile::new_in(parent)?;
    temp.write_all(&bytes)?;
    temp.as_file().sync_all()?;
    temp.persist_noclobber(destination)
        .context("publishing new metadata file")?;
    File::open(parent)?
        .sync_all()
        .context("metadata published, syncing parent directory")?;
    println!(
        "{}",
        serde_json::json!({"files": files.len(), "directories": directories.len(),
        "bytes": bytes.len(), "archive_sha256": hex(archive_hash)})
    );
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;

    fn fixture_archive(entries: &[(&str, &[u8])]) -> Result<Vec<u8>> {
        let mut bytes = Vec::new();
        let mut items = Vec::new();
        let mut chunks = Vec::new();
        let mut recipes = Vec::new();
        for (i, (name, data)) in entries.iter().enumerate() {
            chunks.push(
                serde_json::json!({"offset":bytes.len(),"stored":data.len(),"raw":data.len()}),
            );
            items.push(serde_json::json!({"recipe":i,"bytes":data.len(),"sha256":format!("{:x}",Sha256::digest(data)),"path":name}));
            recipes.push(vec![i]);
            bytes.extend_from_slice(data);
        }
        let offset = bytes.len() as u64;
        bytes.extend_from_slice(&serde_json::to_vec(
            &serde_json::json!({"chunks":chunks,"recipes":recipes,"items":items}),
        )?);
        bytes.extend_from_slice(&offset.to_le_bytes());
        bytes.extend_from_slice(&0u64.to_le_bytes());
        bytes.extend_from_slice(b"ANTLAB05");
        Ok(bytes)
    }

    #[test]
    fn only_publish_matching_ordinary_files() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let path = tmp.path();
        let root = path.join("worktree");
        let parent = root.join("target/release/deps");
        fs::create_dir_all(&parent)?;
        let file = parent.join("libtest.rlib");
        let payload = vec![43; 64 << 10];
        fs::write(&file, &payload)?;
        let name = "tree-00/target/release/deps/libtest.rlib";
        let archive = path.join("base");
        fs::write(&archive, fixture_archive(&[(name, &payload)])?)?;
        let roots = [root.to_str().unwrap().to_owned()];
        let result = path.join("sidecar");
        run(&archive, &result, &roots)?;
        let sidecar = fs::read(&result)?;
        assert_eq!(&sidecar[..8], b"ANTMETA1");
        assert_eq!(sidecar.len(), 56 + 5 * 10 + 32);
        assert!(run(&archive, &result, &roots).is_err());
        assert_eq!(sidecar, fs::read(&result)?);
        let missing = path.join("unpublished");
        let check = || {
            assert!(run(&archive, &missing, &roots).is_err());
            assert!(!missing.exists());
        };
        fs::write(&file, vec![99; payload.len()])?;
        check();
        fs::write(&file, &payload)?;
        let link = path.join("alias");
        fs::hard_link(&file, &link)?;
        check();
        fs::remove_file(&link)?;
        let elsewhere = path.join("other");
        fs::rename(&parent, &elsewhere)?;
        symlink(&elsewhere, &parent)?;
        check();
        fs::remove_file(&parent)?;
        fs::rename(&elsewhere, &parent)?;
        fs::write(
            &archive,
            fixture_archive(&[(name, &payload), (name, &payload)])?,
        )?;
        check();
        fs::write(
            &archive,
            fixture_archive(&[("tree-00/target/release/deps/../outside.rlib", &payload)])?,
        )?;
        check();
        Ok(())
    }
}
