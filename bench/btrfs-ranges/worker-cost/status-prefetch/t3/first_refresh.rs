// Research-only integration. The receipts directory belongs to the private benchmark.
use anyhow::Result;
use std::ffi::{OsStr, OsString};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};

#[allow(dead_code)]
mod reader {
    include!("../bench/btrfs-ranges/worker-cost/status-prefetch/prefetch.rs");

    pub(super) fn prefetch(root: &Path, done: &AtomicBool) -> io::Result<(usize, u64)> {
        prime(root, done)
    }
}

fn marker(root: &Path) -> Option<PathBuf> {
    let dir = PathBuf::from(std::env::var_os("ANTON_TRIAL_RECEIPTS")?);
    let stat = root.metadata().ok()?;
    Some(dir.join(format!("{}-{}", stat.dev(), stat.ino())))
}

pub(super) fn record_hit(root: &Path) {
    if let Some(path) = marker(root) {
        let _ = OpenOptions::new().write(true).create_new(true).open(path);
    }
}

pub(super) fn refresh(git: &Path, args: &[OsString]) -> Result<Option<i32>> {
    if !args.iter().map(OsString::as_os_str).eq([
        "update-index",
        "-q",
        "--refresh",
        "--force-write-index",
    ]
    .map(OsStr::new))
        || std::env::var_os("GIT_INDEX_FILE").is_some()
    {
        return Ok(None);
    }
    let cwd = std::env::current_dir()?;
    let Some(marker) = marker(&cwd) else {
        return Ok(None);
    };
    if fs::remove_file(&marker).is_err() {
        return Ok(None);
    }
    let mut command = Command::new(git).args(args).spawn()?;
    let done = AtomicBool::new(false);
    let (result, work) = std::thread::scope(|scope| {
        let worker = scope.spawn(|| reader::prefetch(&cwd, &done));
        let result = command.wait();
        done.store(true, Ordering::Relaxed);
        (result, worker.join().ok().and_then(Result::ok))
    });
    if let Some((files, bytes)) = work {
        if let Ok(mut log) = OpenOptions::new()
            .create(true)
            .append(true)
            .open(marker.with_file_name("trials.log"))
        {
            let _ = writeln!(log, "{files} {bytes}");
        }
    }
    Ok(Some(result?.code().unwrap_or(1)))
}
