// Standalone native qualification probe. Uses the same pinned-file resolver and
// kernel comparison as the Linux background worker.
#[cfg(target_os = "linux")]
#[path = "../src/file_lock.rs"]
mod file_lock;

#[cfg(target_os = "linux")]
#[allow(dead_code)]
#[path = "../src/linux_worker.rs"]
mod linux_worker;

#[cfg(not(target_os = "linux"))]
fn main() {
    eprintln!("This qualification example requires Linux Btrfs.");
    std::process::exit(1);
}

#[cfg(target_os = "linux")]
fn main() -> anyhow::Result<()> {
    use anyhow::{ensure, Context};
    use std::ffi::OsStr;
    use std::os::unix::fs::MetadataExt;
    use std::path::Path;

    let args: Vec<_> = std::env::args_os().skip(1).collect();
    ensure!(
        args.len() == 3,
        "expected two worktree roots and a relative package file"
    );
    let relative = Path::new(&args[2]);
    ensure!(
        relative.starts_with("node_modules/.bun")
            && relative
                .components()
                .all(|p| matches!(p, std::path::Component::Normal(n) if n != OsStr::new(".git"))),
        "unexpected package path"
    );
    let a = linux_worker::pin_worktree(Path::new(&args[0]))?.context("invalid source root")?;
    let b = linux_worker::pin_worktree(Path::new(&args[1]))?.context("invalid destination root")?;
    ensure!(linux_worker::btrfs_pair(&a, &b)?, "requires Btrfs");
    let mut accepted = 0;
    let mut submitted = 0;
    if let (Some(src), Some(dst)) = (a.open_file(relative)?, b.open_file(relative)?) {
        let (s, d) = (src.metadata()?, dst.metadata()?);
        if (s.dev(), s.ino()) != (d.dev(), d.ino())
            && s.len() == d.len()
            && (1..=64 << 20).contains(&s.len())
        {
            submitted = s.len();
            accepted = linux_worker::dedupe_file(&src, &dst, submitted)?;
        }
    }
    println!("{{\"submitted\":{submitted},\"accepted\":{accepted}}}");
    Ok(())
}
