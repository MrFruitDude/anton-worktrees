//! Research consumer for existing worktrees and an explicitly supplied pack.
#[cfg(target_os = "linux")]
mod linux {
    use anyhow::{ensure, Context, Result};
    use rustix::fs::{openat2, Mode, OFlags, ResolveFlags};
    use std::collections::{BTreeMap, BTreeSet, HashSet};
    use std::ffi::OsStr;
    use std::fs::{File, OpenOptions};
    use std::io::{self, BufRead, BufReader, Write};
    use std::os::fd::AsRawFd;
    use std::os::unix::{ffi::OsStrExt, fs::FileExt, fs::MetadataExt, fs::OpenOptionsExt};
    use std::path::{Component, Path, PathBuf};
    use std::process::{Command, Stdio};

    const PAGE: u64 = 4096;
    const BATCH: usize = 32;
    const RETRY_PER_SPAN: u64 = 16;
    const RETRY_PER_DESTINATION: u64 = 128;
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

    struct Indexed {
        directory: usize,
        oid: Oid,
    }

    fn collect(
        root: &File,
        directory: usize,
        maps: &BTreeMap<Oid, Vec<Span>>,
        candidates: &mut BTreeMap<Oid, Vec<Candidate>>,
        mut related: Option<&mut BTreeMap<PathBuf, Vec<Indexed>>>,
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
            if fields.next() != Some(b"0") || (related.is_none() && !maps.contains_key(&oid)) {
                continue;
            }
            let relative = Path::new(OsStr::from_bytes(&row[tab + 1..]));
            if relative
                .components()
                .any(|c| !matches!(c, Component::Normal(s) if s != ".git"))
            {
                continue;
            }
            if maps.contains_key(&oid) {
                candidates.entry(oid).or_default().push(Candidate {
                    directory,
                    relative: relative.into(),
                });
            }
            if let Some(index) = related.as_mut() {
                index
                    .entry(relative.into())
                    .or_default()
                    .push(Indexed { directory, oid });
            }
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

    fn share<'a>(
        pack: &File,
        span: Span,
        files: impl ExactSizeIterator<Item = &'a File>,
        totals: &mut Totals,
    ) -> Result<u32> {
        let count = files.len();
        let mut r = Request {
            start: span.pack_offset,
            length: span.length,
            count: count as u16,
            reserved1: 0,
            reserved2: 0,
            targets: [Target::default(); BATCH],
        };
        for (slot, file) in r.targets.iter_mut().zip(files) {
            slot.fd = i64::from(file.as_raw_fd());
            slot.offset = span.file_offset;
        }
        totals.calls += 1;
        totals.submitted += span.length * count as u64;
        // Linux UAPI FIDEDUPERANGE compares each destination while holding filesystem locks.
        // Matching bytes may share even during edits. The destination keeps its own inode.
        let result = unsafe { libc::ioctl(pack.as_raw_fd(), 0xc0189436_u32 as _, &mut r) };
        if result < 0 {
            return Err(io::Error::last_os_error().into());
        }
        let mut different = 0;
        for (index, row) in r.targets[..count].iter().enumerate() {
            match row.status {
                0 => totals.accepted += row.shared.min(span.length),
                1 => {
                    totals.different_ranges += 1;
                    different |= 1_u32 << index;
                }
                _ => totals.failed_ranges += 1,
            }
        }
        Ok(different)
    }

    fn object_sizes(repo: &Path, oids: BTreeSet<Oid>) -> Result<BTreeMap<Oid, u64>> {
        if oids.is_empty() {
            return Ok(BTreeMap::new());
        }
        let mut child = Command::new("git")
            .current_dir(repo)
            .env("GIT_OPTIONAL_LOCKS", "0")
            .args(["cat-file", "--batch-check"])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()?;
        let mut stdin = child.stdin.take().context("missing Git stdin")?;
        let output = std::thread::scope(|scope| -> Result<_> {
            let writer = scope.spawn(move || -> io::Result<()> {
                for oid in oids {
                    stdin.write_all(&oid)?;
                    stdin.write_all(b"\n")?;
                }
                Ok(())
            });
            let output = child.wait_with_output()?;
            writer
                .join()
                .map_err(|_| anyhow::anyhow!("Git input writer panicked"))??;
            Ok(output)
        })?;
        ensure!(output.status.success(), "git cat-file --batch-check failed");
        let mut sizes = BTreeMap::new();
        for line in std::str::from_utf8(&output.stdout)?.lines() {
            let mut fields = line.split_whitespace();
            if let (Some(oid), Some("blob"), Some(size), None) =
                (fields.next(), fields.next(), fields.next(), fields.next())
            {
                sizes.insert(
                    Oid::try_from(oid.as_bytes()).context("invalid Git blob ID")?,
                    size.parse()?,
                );
            }
        }
        Ok(sizes)
    }

    #[derive(Default)]
    struct Related {
        totals: Totals,
        retry_pages: u64,
        skipped_retry_pages: u64,
        retry_accepted: u64,
    }

    fn share_related_group(
        pack: &File,
        spans: &[Span],
        files: &[File],
        stats: &mut Related,
    ) -> Result<()> {
        let mut remaining = [RETRY_PER_DESTINATION; BATCH];
        for &span in spans {
            let different = share(pack, span, files.iter(), &mut stats.totals)?;
            let pages = span.length / PAGE;
            if different == 0 || pages <= 1 {
                continue;
            }
            let mut attempts = 0;
            for page in 0..pages.min(RETRY_PER_SPAN) {
                let mut retry = Vec::new();
                for (index, file) in files.iter().enumerate() {
                    if different & (1_u32 << index) != 0 && remaining[index] != 0 {
                        remaining[index] -= 1;
                        retry.push(file);
                    }
                }
                if retry.is_empty() {
                    break;
                }
                attempts += retry.len() as u64;
                let accepted = stats.totals.accepted;
                share(
                    pack,
                    Span {
                        pack_offset: span.pack_offset + page * PAGE,
                        file_offset: span.file_offset + page * PAGE,
                        length: PAGE,
                    },
                    retry.into_iter(),
                    &mut stats.totals,
                )?;
                stats.retry_accepted += stats.totals.accepted - accepted;
            }
            stats.retry_pages += attempts;
            stats.skipped_retry_pages += pages * u64::from(different.count_ones()) - attempts;
        }
        Ok(())
    }

    fn related_share(
        repo: &Path,
        pack: &File,
        maps: &BTreeMap<Oid, Vec<Span>>,
        pinned: &[File],
        index: BTreeMap<PathBuf, Vec<Indexed>>,
        mut seen: HashSet<(u64, u64)>,
    ) -> Result<Related> {
        let sizes = object_sizes(
            repo,
            index
                .values()
                .filter(|members| members.iter().any(|member| maps.contains_key(&member.oid)))
                .flat_map(|members| members.iter().map(|member| member.oid))
                .collect(),
        )?;
        let mut stats = Related::default();
        for (relative, members) in index {
            let mut donors = BTreeMap::<u64, Oid>::new();
            for member in &members {
                let (Some(&length), Some(spans)) = (sizes.get(&member.oid), maps.get(&member.oid))
                else {
                    continue;
                };
                let last = spans.last().context("missing spans")?;
                if last.file_offset + last.length <= length {
                    donors
                        .entry(length)
                        .and_modify(|oid| *oid = (*oid).min(member.oid))
                        .or_insert(member.oid);
                }
            }
            let mut by_donor = BTreeMap::<Oid, Vec<usize>>::new();
            for member in members {
                if maps.contains_key(&member.oid) {
                    continue;
                }
                if let Some(donor) = sizes.get(&member.oid).and_then(|length| donors.get(length)) {
                    by_donor.entry(*donor).or_default().push(member.directory);
                }
            }
            for (donor, directories) in by_donor {
                let length = sizes[&donor];
                for group in directories.chunks(BATCH) {
                    let mut files = Vec::new();
                    for &directory in group {
                        if let Ok(Some(file)) = destination(&pinned[directory], &relative, length) {
                            let meta = file.metadata()?;
                            if meta.len() == length && seen.insert((meta.dev(), meta.ino())) {
                                files.push(file);
                                continue;
                            }
                        }
                        stats.totals.skipped_paths += 1;
                    }
                    if !files.is_empty() {
                        stats.totals.files += files.len();
                        share_related_group(pack, &maps[&donor], &files, &mut stats)?;
                    }
                }
            }
        }
        Ok(stats)
    }

    pub fn run() -> Result<()> {
        let mut args: Vec<PathBuf> = std::env::args_os().skip(1).map(PathBuf::from).collect();
        let enable_related = args
            .first()
            .is_some_and(|arg| arg.as_os_str() == "--related");
        if enable_related {
            args.remove(0);
        }
        ensure!(
            args.len() == 3,
            "usage: aligned-share [--related] PACK SPANS.tsv REPO"
        );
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
        let mut related = enable_related.then(BTreeMap::new);
        let mut seen_exact = HashSet::new();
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
                    && collect(
                        &root,
                        pinned.len(),
                        &maps,
                        &mut candidates,
                        related.as_mut(),
                    )
                    .is_ok()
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
                    if let Ok(Some(file)) =
                        destination(&pinned[p.directory], &p.relative, required_len)
                    {
                        let meta = file.metadata()?;
                        let identity = (meta.dev(), meta.ino());
                        if seen.insert(identity) {
                            if enable_related {
                                seen_exact.insert(identity);
                            }
                            files.push(file);
                            continue;
                        }
                    }
                    totals.skipped_paths += 1;
                }
                if files.is_empty() {
                    continue;
                }
                totals.files += files.len();
                for &span in &maps[&oid] {
                    share(&pack, span, files.iter(), &mut totals)?;
                }
            }
        }
        let extra = if let Some(index) = related {
            let stats = related_share(&args[2], &pack, &maps, &pinned, index, seen_exact)?;
            let t = stats.totals;
            format!(",\"related\":{{\"files\":{},\"skipped_paths\":{},\"calls\":{},\"submitted\":{},\"accepted\":{},\"different_ranges\":{},\"failed_ranges\":{},\"retry_pages\":{},\"skipped_retry_pages\":{},\"retry_accepted\":{}}}",
                t.files, t.skipped_paths, t.calls, t.submitted, t.accepted, t.different_ranges, t.failed_ranges,
                stats.retry_pages, stats.skipped_retry_pages, stats.retry_accepted)
        } else {
            String::new()
        };
        println!("{{\"worktrees\":{},\"skipped_worktrees\":{},\"files\":{},\"skipped_paths\":{},\"calls\":{},\"submitted\":{},\"accepted\":{},\"different_ranges\":{},\"failed_ranges\":{}{extra}}}",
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
