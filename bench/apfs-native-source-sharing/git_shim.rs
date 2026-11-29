use anyhow::{ensure, Context, Result};
use std::{
    env,
    ffi::{OsStr, OsString},
    fs::{self, DirBuilder},
    io::Write,
    os::unix::{ffi::OsStrExt, fs::DirBuilderExt, process::CommandExt},
    path::{Path, PathBuf},
    process::{self, Command},
    time::Instant,
};

mod apfs_donor;

fn git_program() -> Result<PathBuf> {
    let git = env::var_os("APFS_PROBE_GIT").context("missing Git executable")?;
    ensure!(git == "/usr/bin/git" || git == "/opt/homebrew/bin/git", "unexpected Git");
    Ok(PathBuf::from(git))
}
const TREE: &str = "b9fd7825cf27b09c946322d8f54d52884813154b";

fn hex(bytes: &[u8]) -> bool {
    matches!(bytes.len(), 40 | 64)
        && bytes
            .iter()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
}

fn private_oracle(args: &[OsString]) -> Result<Option<PathBuf>> {
    let Some([worktree, command, reset, update, tree]) = args.get(args.len().saturating_sub(5)..)
        .and_then(|suffix| <&[OsString; 5]>::try_from(suffix).ok())
    else {
        return Ok(None);
    };
    if command != "read-tree" || reset != "--reset" || update != "-u" || tree != TREE {
        return Ok(None);
    }
    let Some(oracle) = worktree.as_bytes().strip_prefix(b"--work-tree=") else {
        return Ok(None);
    };
    let oracle = PathBuf::from(OsStr::from_bytes(oracle));
    let profile = PathBuf::from(env::var_os("APFS_PROBE_PROFILE").context("missing profile")?);
    let relative = oracle.strip_prefix(profile.join("caches/worktree-checkouts"));
    let Ok(relative) = relative else {
        return Ok(None);
    };
    let parts: Vec<_> = relative.iter().collect();
    let [bucket, stage, files] = parts.as_slice() else {
        return Ok(None);
    };
    let bucket = bucket.to_str().context("non-UTF-8 bucket")?;
    let stage = stage.to_str().context("non-UTF-8 staging name")?;
    let uuid = stage.strip_prefix(".staging-").context("not a build staging folder")?;
    ensure!(
        bucket.len() == 16 && bucket.bytes().all(|b| b.is_ascii_hexdigit()) && uuid.len() == 36
            && uuid.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-') && files == &"files",
        "unexpected staging path"
    );
    ensure!(oracle.canonicalize()? == oracle, "staging path crosses a symlink");
    let stage = oracle.parent().context("missing staging parent")?;
    ensure!(
        env::var_os("GIT_INDEX_FILE").as_deref() == Some(stage.join("index").as_os_str()),
        "Git index is outside staging"
    );
    ensure!(!stage.join("directories").exists(), "cache already prepared");
    ensure!(oracle.read_dir()?.next().is_none(), "Git oracle is not fresh");
    Ok(Some(oracle))
}

fn probe(args: &[OsString], oracle: &Path) -> Result<i32> {
    let start = Instant::now();
    let status = Command::new(git_program()?).args(args).status()?;
    if !status.success() {
        return Ok(status.code().unwrap_or(1));
    }
    let git_ms = start.elapsed().as_secs_f64() * 1000.0;
    let share_start = Instant::now();
    let candidate = env::var("APFS_PROBE_SHARE")? == "1";
    let source = PathBuf::from(env::var_os("APFS_PROBE_SOURCE").context("missing source")?);
    let source_rows = Command::new(git_program()?)
        .arg("-C")
        .arg(&source)
        .args(["ls-tree", "-rz", TREE])
        .env_remove("GIT_INDEX_FILE")
        .output()?;
    ensure!(source_rows.status.success(), "pinned source tree unavailable");
    if candidate {
        let scratch = oracle.parent().unwrap().join(".apfs-probe");
        DirBuilder::new().mode(0o700).create(&scratch)?;
        let shared = apfs_donor::share(&source, oracle, &scratch, &source_rows.stdout);
        apfs_donor::clear_workspace(&scratch)?;
        fs::remove_dir(&scratch)?;
        shared?;
    }
    let share_ms = share_start.elapsed().as_secs_f64() * 1000.0;
    let log = env::var_os("APFS_PROBE_TELEMETRY").context("missing telemetry path")?;
    let mut log = fs::OpenOptions::new().append(true).create(true).open(log)?;
    writeln!(log, "{{\"candidate\":{candidate},\"git_oracle_ms\":{git_ms},\"post_git_ms\":{share_ms}}}")?;
    Ok(0)
}

fn main() -> Result<()> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    match private_oracle(&args)? {
        Some(oracle) => process::exit(probe(&args, &oracle)?),
        None => Err(Command::new(git_program()?).args(args).exec().into()),
    }
}
