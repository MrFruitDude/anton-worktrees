//! Research consumer for existing worktrees and an explicitly supplied pack.
#[cfg(target_os = "linux")]
mod linux {
    use anyhow::{ensure, Context, Result};
    use rustix::fs::{openat2, Mode, OFlags, ResolveFlags};
    use std::collections::{BTreeMap, HashSet};
    use std::ffi::OsStr;
    use std::fs::{File, OpenOptions};
    use std::io::{self, BufRead, BufReader};
    use std::os::fd::AsRawFd;
    use std::os::unix::{ffi::OsStrExt, fs::FileExt, fs::MetadataExt, fs::OpenOptionsExt};
    use std::path::{Component, Path, PathBuf};
    use std::process::Command;

    const PAGE: u64 = 4096;
    const BATCH: usize = 32;
    type Oid = [u8; 40];

    #[derive(Clone, Copy)]
    struct Span {
        pack_offset: u64,
        file_offset: u64,
        length: u64,
    }

    fn spans(path: &Path, pack_size: u64, pack_id: &[u8; 20]) -> Result<BTreeMap<Oid, Vec<Span>>> {
        let mut by_oid = BTreeMap::<Oid, Vec<Span>>::new();
        let mut lines = BufReader::new(File::open(path)?).lines();
        let id: String = pack_id.iter().map(|b| format!("{b:02x}")).collect();
        ensure!(
            lines.next().transpose()?.as_deref() == Some(&format!("anton-pack-spans-v1\t{id}")),
            "map does not identify this pack; generate a new bound map"
        );
        for line in lines {
            let line = line?;
            let values: Vec<_> = line.split('\t').collect();
            ensure!(values.len() == 4, "span must have four columns");
            let oid = Oid::try_from(values[0].as_bytes()).context("invalid blob ID length")?;
            ensure!(
                oid.iter()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(b)),
                "invalid blob ID"
            );
            let span = Span {
                pack_offset: values[1].parse()?,
                file_offset: values[2].parse()?,
                length: values[3].parse()?,
            };
            ensure!(
                span.length > 0
                    && span.pack_offset >= PAGE
                    && [span.pack_offset, span.file_offset, span.length]
                        .iter()
                        .all(|x| x % PAGE == 0)
                    && span
                        .pack_offset
                        .checked_add(span.length)
                        .is_some_and(|end| end <= pack_size)
                    && span.file_offset.checked_add(span.length).is_some(),
                "invalid span"
            );
            let entries = by_oid.entry(oid).or_default();
            let end = entries.last().map_or(0, |s| s.file_offset + s.length);
            ensure!(span.file_offset == end, "overlapping or missing file span");
            entries.push(span);
        }
        Ok(by_oid)
    }

    fn git(repo: &Path, args: &[&str]) -> Result<Vec<u8>> {
        let out = Command::new("git")
            .current_dir(repo)
            .env("GIT_OPTIONAL_LOCKS", "0")
            .args(args)
            .output()?;
        ensure!(
            out.status.success(),
            "git {args:?} in {}: {}",
            repo.display(),
            String::from_utf8_lossy(&out.stderr)
        );
        Ok(out.stdout)
    }

    fn common_dir(repo: &Path) -> Result<(u64, u64)> {
        let path = git(
            repo,
            &["rev-parse", "--path-format=absolute", "--git-common-dir"],
        )?;
        let path = path
            .strip_suffix(b"\n")
            .context("invalid Git directory output")?;
        let meta = std::fs::metadata(Path::new(OsStr::from_bytes(path)))?;
        Ok((meta.dev(), meta.ino()))
    }

    fn roots(repo: &Path) -> Result<Vec<PathBuf>> {
        let mut roots = Vec::new();
        let listing = git(repo, &["worktree", "list", "--porcelain", "-z"])?;
        let mut path = None;
        let mut skip = false;
        for row in listing.split(|&b| b == 0) {
            if row.is_empty() {
                if let Some(p) = path.take().filter(|_| !skip) {
                    roots.push(p);
                }
                skip = false;
            } else if let Some(bytes) = row.strip_prefix(b"worktree ") {
                path = Some(PathBuf::from(OsStr::from_bytes(bytes)));
            } else if row == b"bare" || row.starts_with(b"prunable") {
                skip = true;
            }
        }
        Ok(roots)
    }

    struct Candidate {
        directory: usize,
        relative: PathBuf,
    }

    fn collect(
        root: &File,
        directory: usize,
        maps: &BTreeMap<Oid, Vec<Span>>,
        candidates: &mut BTreeMap<Oid, Vec<Candidate>>,
    ) -> Result<()> {
        let pinned = PathBuf::from(format!("/proc/self/fd/{}", root.as_raw_fd()));
        for row in git(&pinned, &["ls-files", "--full-name", "--stage", "-z"])?.split(|&b| b == 0) {
            let Some(tab) = row.iter().position(|&b| b == b'\t') else {
                continue;
            };
            let mut fields = row[..tab].split(|&b| b == b' ');
            if !matches!(fields.next(), Some(b"100644" | b"100755")) {
                continue;
            }
            let Some(oid) = fields.next().and_then(|o| Oid::try_from(o).ok()) else {
                continue;
            };
            if fields.next() != Some(b"0") || !maps.contains_key(&oid) {
                continue;
            }
            let relative = Path::new(OsStr::from_bytes(&row[tab + 1..]));
            if relative
                .components()
                .any(|c| !matches!(c, Component::Normal(s) if s != ".git"))
            {
                continue;
            }
            candidates.entry(oid).or_default().push(Candidate {
                directory,
                relative: relative.into(),
            });
        }
        Ok(())
    }

    fn destination(root: &File, relative: &Path, required_len: u64) -> Result<Option<File>> {
        let anchor: File = openat2(
            root,
            relative,
            OFlags::PATH | OFlags::CLOEXEC,
            Mode::empty(),
            ResolveFlags::BENEATH | ResolveFlags::NO_SYMLINKS | ResolveFlags::NO_XDEV,
        )?
        .into();
        let metadata = anchor.metadata()?;
        if !metadata.is_file()
            || metadata.uid() != unsafe { libc::geteuid() }
            || metadata.len() < required_len
        {
            return Ok(None);
        }
        let file = OpenOptions::new()
            .read(true)
            .open(format!("/proc/self/fd/{}", anchor.as_raw_fd()))?;
        let hole = unsafe { libc::lseek(file.as_raw_fd(), 0, libc::SEEK_HOLE) };
        Ok((hole >= 0 && hole as u64 == metadata.len()).then_some(file))
    }

    #[repr(C)]
    #[derive(Copy, Clone, Default)]
    struct Target {
        fd: i64,
        offset: u64,
        shared: u64,
        status: i32,
        reserved: u32,
    }

    #[repr(C)]
    struct Request {
        start: u64,
        length: u64,
        count: u16,
        reserved1: u16,
        reserved2: u32,
        targets: [Target; BATCH],
    }

    #[derive(Default)]
    struct Totals {
        files: usize,
        skipped_paths: usize,
        skipped_worktrees: usize,
        calls: u64,
        submitted: u64,
        accepted: u64,
        failed_ranges: u64,
        different_ranges: u64,
    }

    fn share(pack: &File, span: Span, files: &[File], totals: &mut Totals) -> Result<()> {
        let mut r = Request {
            start: span.pack_offset,
            length: span.length,
            count: files.len() as u16,
            reserved1: 0,
            reserved2: 0,
            targets: [Target::default(); BATCH],
        };
        for (slot, file) in r.targets.iter_mut().zip(files) {
            slot.fd = i64::from(file.as_raw_fd());
            slot.offset = span.file_offset;
        }
        totals.calls += 1;
        totals.submitted += span.length * files.len() as u64;
        // Linux UAPI FIDEDUPERANGE compares each destination while holding filesystem locks.
        // Matching bytes may share even during edits. The destination keeps its own inode.
        let result = unsafe { libc::ioctl(pack.as_raw_fd(), 0xc0189436_u32 as _, &mut r) };
        if result < 0 {
            return Err(io::Error::last_os_error().into());
        }
        for row in &r.targets[..files.len()] {
            match row.status {
                0 => totals.accepted += row.shared.min(span.length),
                1 => totals.different_ranges += 1,
                _ => totals.failed_ranges += 1,
            }
        }
        Ok(())
    }

    pub fn run() -> Result<()> {
        let args: Vec<PathBuf> = std::env::args_os().skip(1).map(PathBuf::from).collect();
        ensure!(args.len() == 3, "usage: aligned-share PACK SPANS.tsv REPO");
        let pack = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(&args[0])?;
        let metadata = pack.metadata()?;
        ensure!(metadata.is_file(), "expected a regular pack file");
        ensure!(
            i128::from(rustix::fs::fstatfs(&pack)?.f_type) == i128::from(libc::BTRFS_SUPER_MAGIC),
            "Btrfs required"
        );
        let mut header = [0; 8];
        pack.read_exact_at(&mut header, 0)?;
        ensure!(
            metadata.len() >= 32 && &header == b"PACK\0\0\0\x02",
            "expected a version 2 Git pack"
        );
        let mut id = [0; 20];
        pack.read_exact_at(&mut id, metadata.len() - 20)?;
        let maps = spans(&args[1], metadata.len() - 20, &id)?;
        let common = common_dir(&args[2])?;
        let mut candidates = BTreeMap::new();
        let mut pinned = Vec::new();
        let mut totals = Totals::default();
        for path in roots(&args[2])? {
            let Ok(root) = OpenOptions::new()
                .read(true)
                .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW)
                .open(path)
            else {
                totals.skipped_worktrees += 1;
                continue;
            };
            if root.metadata()?.uid() == unsafe { libc::geteuid() }
                && i128::from(rustix::fs::fstatfs(&root)?.f_type)
                    == i128::from(libc::BTRFS_SUPER_MAGIC)
            {
                let path = PathBuf::from(format!("/proc/self/fd/{}", root.as_raw_fd()));
                if common_dir(&path).ok() == Some(common)
                    && collect(&root, pinned.len(), &maps, &mut candidates).is_ok()
                {
                    pinned.push(root);
                    continue;
                }
            }
            totals.skipped_worktrees += 1;
        }
        for (oid, paths) in candidates {
            let last = maps[&oid].last().context("missing spans")?;
            let required_len = last.file_offset + last.length;
            let mut seen = HashSet::new();
            for group in paths.chunks(BATCH) {
                let mut files = Vec::new();
                for p in group {
                    match destination(&pinned[p.directory], &p.relative, required_len) {
                        Ok(Some(f)) if seen.insert((f.metadata()?.dev(), f.metadata()?.ino())) => {
                            files.push(f)
                        }
                        _ => totals.skipped_paths += 1,
                    }
                }
                if files.is_empty() {
                    continue;
                }
                totals.files += files.len();
                for &span in &maps[&oid] {
                    share(&pack, span, &files, &mut totals)?;
                }
            }
        }
        println!("{{\"worktrees\":{},\"skipped_worktrees\":{},\"files\":{},\"skipped_paths\":{},\"calls\":{},\"submitted\":{},\"accepted\":{},\"different_ranges\":{},\"failed_ranges\":{}}}",
            pinned.len(), totals.skipped_worktrees, totals.files, totals.skipped_paths, totals.calls, totals.submitted,
            totals.accepted, totals.different_ranges, totals.failed_ranges);
        Ok(())
    }
}

fn main() -> anyhow::Result<()> {
    #[cfg(target_os = "linux")]
    return linux::run();
    #[cfg(not(target_os = "linux"))]
    anyhow::bail!("range sharing requires Btrfs on Linux");
}
