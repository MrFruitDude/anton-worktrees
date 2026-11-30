// Standalone Linux benchmark for the first status of a newly created worktree.
use std::ffi::{c_char, c_int, c_long, CString, OsStr};
use std::fs::{File, OpenOptions};
use std::io::{self, Read};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;
use std::process::{Command, ExitCode};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::thread;

#[repr(C)]
struct OpenHow {
    flags: u64,
    mode: u64,
    resolve: u64,
}

unsafe extern "C" {
    fn syscall(
        n: c_long,
        dir: c_int,
        name: *const c_char,
        how: *const OpenHow,
        size: usize,
    ) -> c_long;
}

fn warm_file(dir: &File, name: &[u8], buf: &mut [u8], done: &AtomicBool) -> io::Result<u64> {
    let name = CString::new(name)?;
    // Linux x86-64 openat2. Pin beneath the checkout, disallow symlinks and mount
    // crossings, suppress atime updates and avoid blocking on replaced files.
    let how = OpenHow {
        flags: 0o1000000 | 0o2000000 | 0o4000, // O_NOATIME | O_CLOEXEC | O_NONBLOCK
        mode: 0,
        resolve: 0x08 | 0x04 | 0x01, // BENEATH | NO_SYMLINKS | NO_XDEV
    };
    let fd = unsafe {
        syscall(
            437,
            dir.as_raw_fd(),
            name.as_ptr(),
            &how,
            size_of::<OpenHow>(),
        )
    };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    let mut file = unsafe { File::from_raw_fd(fd as i32) };
    if !file.metadata()?.is_file() {
        return Ok(0);
    }
    let mut bytes = 0;
    while !done.load(Ordering::Relaxed) {
        let count = file.read(buf)?;
        if count == 0 {
            break;
        }
        bytes += count as u64;
    }
    Ok(bytes)
}

fn prime(root: &Path, done: &AtomicBool) -> io::Result<(usize, u64)> {
    let dir = OpenOptions::new()
        .read(true)
        .custom_flags(0o200000 | 0o400000)
        .open(root)?; // directory, nofollow
    let listing = Command::new("/usr/bin/git")
        .arg("-C")
        .arg(root)
        .args(["ls-files", "-z"])
        .output()?;
    if !listing.status.success() {
        return Ok((0, 0));
    }
    let names: Vec<_> = listing
        .stdout
        .split(|b| *b == 0)
        .filter(|s| !s.is_empty())
        .collect();
    let cursor = AtomicUsize::new(0);
    thread::scope(|scope| {
        let mut workers = Vec::new();
        for _ in 0..4 {
            workers.push(scope.spawn(|| {
                let mut buf = vec![0; 64 * 1024];
                let (mut files, mut bytes) = (0, 0);
                while !done.load(Ordering::Relaxed) {
                    let index = cursor.fetch_add(1, Ordering::Relaxed);
                    let Some(name) = names.get(index) else { break };
                    if let Ok(n) = warm_file(&dir, name, &mut buf, done) {
                        files += 1;
                        bytes += n;
                    }
                }
                (files, bytes)
            }));
        }
        let (mut files, mut bytes) = (0, 0);
        for worker in workers {
            let (n, b) = worker
                .join()
                .map_err(|_| io::Error::other("read worker panicked"))?;
            files += n;
            bytes += b;
        }
        Ok((files, bytes))
    })
}

fn run(root: &OsStr) -> io::Result<ExitCode> {
    let mut git = Command::new("/usr/bin/git")
        .arg("-C")
        .arg(root)
        .args(["status", "--porcelain=v1"])
        .spawn()?;
    let done = AtomicBool::new(false);
    thread::scope(|scope| {
        let reads = scope.spawn(|| prime(Path::new(root), &done));
        let status = git.wait();
        done.store(true, Ordering::Relaxed);
        let (files, bytes) = reads
            .join()
            .map_err(|_| io::Error::other("prefetch thread panicked"))??;
        eprintln!("prefetch {files} {bytes}");
        Ok(ExitCode::from(status?.code().unwrap_or(1) as u8))
    })
}

fn main() -> io::Result<ExitCode> {
    let path = std::env::args_os()
        .nth(1)
        .ok_or_else(|| io::Error::other("expected worktree directory"))?;
    run(&path)
}
