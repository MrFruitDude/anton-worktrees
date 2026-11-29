//! Linux experiment for a private read-only FUSE target, opened after mounting.
use anyhow::{bail, ensure, Context, Result};
use rustix::fs::{open, openat, Mode, OFlags};
use serde::{Deserialize, Serialize};
use std::{
    fs::{self, File},
    io::{self, Read},
    os::fd::AsRawFd,
    os::unix::fs::{FileExt, MetadataExt},
    path::{Component, Path, PathBuf},
};

const BYTE_BUDGET: usize = 32 << 20;
const FILE_LIMIT: usize = 4096;
const FILE_SIZE_LIMIT: usize = 256 << 20;
const PROFILE_LIMIT: u64 = 1 << 20;

#[derive(Serialize, Deserialize)]
struct Selection {
    path: PathBuf,
    size: usize,
    // Byte offsets and lengths. Include a partial final page only up to EOF.
    spans: Vec<(usize, usize)>,
}

#[derive(Serialize, Deserialize)]
struct Profile {
    generation: String,
    page_size: usize,
    files_examined: usize,
    files: Vec<Selection>,
}

fn page_size() -> Result<usize> {
    let size = unsafe { libc::sysconf(libc::_SC_PAGESIZE) };
    ensure!(size > 0);
    Ok(size as usize)
}

fn mapped_pages(file: &File, size: usize, page: usize) -> io::Result<Vec<u8>> {
    if size == 0 {
        return Ok(Vec::new());
    }
    let mut flags = vec![0; size.div_ceil(page)];
    // PROT_NONE lets mincore query residency without reading the file or faulting pages in.
    let map = unsafe {
        libc::mmap(
            std::ptr::null_mut(),
            size,
            libc::PROT_NONE,
            libc::MAP_PRIVATE,
            file.as_raw_fd(),
            0,
        )
    };
    if map == libc::MAP_FAILED {
        return Err(io::Error::last_os_error());
    }
    let result = unsafe { libc::mincore(map, size, flags.as_mut_ptr()) };
    let err = (result < 0).then(io::Error::last_os_error);
    if unsafe { libc::munmap(map, size) } < 0 {
        return Err(io::Error::last_os_error());
    }
    if let Some(err) = err {
        return Err(err);
    }
    Ok(flags)
}

fn artifact(root: &Path, relative: &Path) -> Result<File> {
    let directory = OFlags::RDONLY | OFlags::CLOEXEC | OFlags::NOFOLLOW | OFlags::DIRECTORY;
    let mut fd = open(root, directory, Mode::empty())?;
    let mut parts = relative.components().peekable();
    while let Some(component) = parts.next() {
        let Component::Normal(name) = component else {
            bail!("invalid relative path")
        };
        if parts.peek().is_some() {
            fd = openat(fd, name, directory, Mode::empty())?;
        } else {
            let flags = OFlags::RDONLY | OFlags::CLOEXEC | OFlags::NOFOLLOW | OFlags::NONBLOCK;
            let file = File::from(openat(fd, name, flags, Mode::empty())?);
            ensure!(file.metadata()?.is_file(), "expected regular file");
            return Ok(file);
        }
    }
    bail!("empty relative path")
}

fn scan(root: &Path, generation: String) -> Result<Profile> {
    let page = page_size()?;
    let mut result = Profile {
        generation,
        page_size: page,
        files_examined: 0,
        files: Vec::new(),
    };
    let mut todo = vec![root.to_path_buf()];
    let mut names = Vec::new();
    while let Some(dir) = todo.pop() {
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            let ty = entry.file_type()?;
            if ty.is_dir() {
                todo.push(entry.path());
            } else if ty.is_file() {
                names.push(entry.path().strip_prefix(root)?.to_owned());
                ensure!(names.len() <= FILE_LIMIT, "too many files");
            }
        }
    }
    names.sort();
    let mut remaining = BYTE_BUDGET;
    for name in names {
        let file = artifact(root, &name)?;
        let len = usize::try_from(file.metadata()?.len())?;
        ensure!(len <= FILE_SIZE_LIMIT, "file exceeds study limit");
        let pages = mapped_pages(&file, len, page)?;
        result.files_examined += 1;
        let mut spans: Vec<(usize, usize)> = Vec::new();
        for (index, flag) in pages.into_iter().enumerate() {
            let start = index * page;
            let count = page.min(len - start);
            if flag & 1 == 0 || count > remaining {
                continue;
            }
            if let Some(last) = spans.last_mut().filter(|last| last.0 + last.1 == start) {
                last.1 += count;
            } else {
                spans.push((start, count));
            }
            remaining -= count;
        }
        if !spans.is_empty() {
            result.files.push(Selection {
                path: name,
                size: len,
                spans,
            });
        }
    }
    Ok(result)
}

fn known_resident(file: &File, meta: &fs::Metadata, page: usize) -> Option<Vec<u8>> {
    // Linux can report every page resident to callers who don't own the inode.
    // Only trust the result on the caller-owned, read-only FUSE projection.
    if meta.uid() != unsafe { libc::geteuid() }
        || rustix::fs::fstatfs(file).ok()?.f_type != 0x6573_5546
        || !rustix::fs::fstatvfs(file)
            .ok()?
            .f_flag
            .contains(rustix::fs::StatVfsMountFlags::RDONLY)
    {
        return None;
    }
    mapped_pages(file, meta.len() as usize, page).ok()
}

fn read_range(file: &File, mut start: usize, end: usize, buffer: &mut [u8]) -> io::Result<()> {
    while start < end {
        let bytes = (end - start).min(buffer.len());
        file.read_exact_at(&mut buffer[..bytes], start as u64)?;
        start += bytes;
    }
    Ok(())
}

fn read_missing(
    file: &File,
    mut start: usize,
    end: usize,
    resident: &[u8],
    page: usize,
    buffer: &mut [u8],
) -> io::Result<()> {
    let first = start / page;
    let last = (end - 1) / page;
    for (offset, flag) in resident[first..=last].iter().enumerate() {
        if flag & 1 != 0 {
            let cached = (first + offset) * page;
            read_range(file, start, cached, buffer)?;
            start = (cached + page).min(end);
        }
    }
    read_range(file, start, end, buffer)
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum WarmMode {
    Buffered,
    Exact,
    Missing,
}

fn warm(root: &Path, generation: &str, path: &Path, mode: WarmMode) -> Result<usize> {
    let mut encoded = Vec::new();
    File::open(path)?
        .take(PROFILE_LIMIT + 1)
        .read_to_end(&mut encoded)?;
    ensure!(encoded.len() as u64 <= PROFILE_LIMIT, "profile too large");
    let profile: Profile = serde_json::from_slice(&encoded)?;
    ensure!(
        profile.generation == generation && profile.page_size == page_size()?,
        "different generation or pages"
    );
    ensure!(profile.files.len() <= FILE_LIMIT);
    let mut copied = 0usize;
    let mut buffer = vec![0; 128 << 10];
    for selection in profile.files {
        let file = artifact(root, &selection.path)?;
        if mode != WarmMode::Buffered {
            // The learned profile already includes the pages the kernel read ahead
            // for the compiler. A second round of speculative reads can exceed it.
            rustix::fs::fadvise(&file, 0, None, rustix::fs::Advice::Random)?;
        }
        let meta = file.metadata()?;
        ensure!(selection.size <= FILE_SIZE_LIMIT && meta.len() == selection.size as u64);
        let resident = (mode == WarmMode::Missing)
            .then(|| known_resident(&file, &meta, profile.page_size))
            .flatten();
        let mut last_end = 0;
        for (start, len) in selection.spans {
            let end = start.checked_add(len).context("range overflow")?;
            ensure!(
                len > 0 && start >= last_end && end <= selection.size,
                "invalid range"
            );
            ensure!(len <= BYTE_BUDGET - copied, "profile exceeds budget");
            if let Some(resident) = resident.as_deref() {
                read_missing(&file, start, end, resident, profile.page_size, &mut buffer)?;
            } else {
                read_range(&file, start, end, &mut buffer)?;
            }
            copied += len;
            last_end = end;
        }
    }
    Ok(copied)
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().collect();
    ensure!(
        args.len() >= 4,
        "use scan ROOT GENERATION or warm|warm-exact|warm-missing ROOT GENERATION PROFILE"
    );
    let root = Path::new(&args[2]);
    let generation = args[3].to_str().context("invalid generation")?;
    match (args[1].to_str(), args.len()) {
        (Some("scan"), 4) => {
            serde_json::to_writer(io::stdout().lock(), &scan(root, generation.to_string())?)?
        }
        (Some(command @ ("warm" | "warm-exact" | "warm-missing")), 5) => {
            let mode = match command {
                "warm-missing" => WarmMode::Missing,
                "warm-exact" => WarmMode::Exact,
                _ => WarmMode::Buffered,
            };
            println!("{}", warm(root, generation, Path::new(&args[4]), mode)?)
        }
        _ => bail!("invalid arguments"),
    }
    Ok(())
}
