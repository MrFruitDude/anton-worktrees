// Exercise the installed controller and Git shim, including cold misses which
// request a background warm. A clean status alone cannot demonstrate reuse.
use super::*;
use fs2::FileExt;
use sha2::{Digest, Sha256};
use std::os::fd::AsRawFd;
use std::os::macos::fs::MetadataExt as MacMetadataExt;

struct Fixture {
    s: Sandbox,
    repo: PathBuf,
    bucket: PathBuf,
}

impl Fixture {
    fn new() -> Self {
        let s = Sandbox::new();
        s.run("install");
        let repo = s.home.canonicalize().unwrap().join("repo");
        let id = format!(
            "{:x}",
            Sha256::digest(repo.join(".git").as_os_str().as_encoded_bytes())
        );
        let bucket = s.state.join("seeds").join(&id).join("rust-v1").join(id);
        let f = Self { s, repo, bucket };
        f.git(
            &f.s.home,
            &["init", "-qb", "main", f.repo.to_str().unwrap()],
        );
        f.git(&f.repo, &["config", "user.name", "test"]);
        f.git(&f.repo, &["config", "user.email", "test@example.invalid"]);
        write(&f.repo.join("stable"), vec![72; 8192]);
        write(&f.repo.join("data"), vec![19; 512 * 1024]);
        write(&f.repo.join("kind"), "initial\n");
        write(&f.repo.join("Case"), "case\n");
        symlink("kind", f.repo.join("link")).unwrap();
        f.commit("base");
        success(
            f.command(&f.s.user_cmd())
                .arg("register")
                .arg(&f.repo)
                .output()
                .unwrap(),
        );
        f
    }
    fn command(&self, exe: &Path) -> Command {
        let mut cmd = self.s.command(exe);
        let paths = [
            self.s.stubs.as_path(),
            Path::new("/opt/homebrew/bin"),
            Path::new("/usr/local/bin"),
            Path::new("/usr/bin"),
            Path::new("/bin"),
        ];
        let git = paths[1..]
            .iter()
            .map(|d| d.join("git"))
            .find(|p| p.is_file())
            .unwrap();
        cmd.env("PATH", std::env::join_paths(paths).unwrap())
            .env("ANTON_TEST_GIT", git)
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .env("STRATA_TRACE", self.s.home.join("hits"));
        cmd
    }
    fn git(&self, dir: &Path, args: &[&str]) -> Vec<u8> {
        success(
            self.command(&self.s.state.join("bin/git"))
                .arg("-C")
                .arg(dir)
                .args(args)
                .output()
                .unwrap(),
        )
        .stdout
    }
    fn commit(&self, name: &str) {
        self.git(&self.repo, &["add", "-A"]);
        self.git(&self.repo, &["commit", "-qm", name]);
    }
    fn warm(&self) -> String {
        String::from_utf8(
            success(
                self.command(&self.s.user_cmd())
                    .arg("warm")
                    .output()
                    .unwrap(),
            )
            .stdout,
        )
        .unwrap()
    }
    fn ready(&self) -> bool {
        let ok = self.warm().contains(r#"{"warm":true}"#);
        assert!(
            ok || std::env::var_os("STRATA_REQUIRE_NATIVE").is_none(),
            "expected accelerated warm"
        );
        ok
    }
    fn checkout(&self, branch: &str, out: &str) -> PathBuf {
        let path = self.s.home.join(out);
        self.git(
            &self.repo,
            &[
                "worktree",
                "add",
                "--detach",
                path.to_str().unwrap(),
                branch,
            ],
        );
        path
    }
    fn bundles(&self) -> Vec<PathBuf> {
        fs::read_dir(&self.bucket)
            .unwrap()
            .map(|e| e.unwrap().path())
            .filter(|p| p.join("tree").is_dir())
            .collect()
    }
    fn clear(&self) {
        success(
            self.command(&self.s.user_cmd())
                .arg("clear-seeds")
                .output()
                .unwrap(),
        );
    }
}

// Darwin F_LOG2PHYS_EXT uses a packed struct containing u32, i64, i64.
fn physical(file: &Path, offset: i64) -> i64 {
    let file = fs::File::open(file).unwrap();
    let mut buf = [0u8; 20];
    buf[4..12].copy_from_slice(&4096i64.to_ne_bytes());
    buf[12..20].copy_from_slice(&offset.to_ne_bytes());
    let ret = unsafe { libc::fcntl(file.as_raw_fd(), 65, buf.as_mut_ptr()) };
    assert_eq!(ret, 0, "{}", std::io::Error::last_os_error());
    assert!(i64::from_ne_bytes(buf[4..12].try_into().unwrap()) >= 4096);
    let addr = i64::from_ne_bytes(buf[12..20].try_into().unwrap());
    assert!(addr >= 0);
    addr
}

#[test]
fn requested_siblings_share_extents_and_deliver_native_git_worktrees() {
    let f = Fixture::new();
    for (i, branch) in ["left", "right"].iter().enumerate() {
        f.git(&f.repo, &["checkout", "-qb", branch, "main"]);
        let mut data = vec![19; 512 * 1024];
        data[256 * 1024] = 77;
        data[4095..4100].fill((i + 1) as u8);
        write(&f.repo.join("data"), data);
        if i == 0 {
            fs::remove_file(f.repo.join("kind")).unwrap();
            write(&f.repo.join("kind/leaf"), "left\n");
        } else {
            fs::set_permissions(f.repo.join("kind"), fs::Permissions::from_mode(0o755)).unwrap();
            fs::remove_file(f.repo.join("link")).unwrap();
            symlink("data", f.repo.join("link")).unwrap();
        }
        f.commit(branch);
    }
    f.git(&f.repo, &["checkout", "-q", "main"]);
    if !f.ready() {
        return;
    }
    // A previous-format exact cache has no donor pointer.
    fs::remove_file(f.bucket.join("last-built-commit")).unwrap();
    assert!(f.ready());
    let base = f.checkout("main", "base");
    let mut prior = base;
    let mut hits = 1;
    for (i, branch) in ["left", "right"].iter().enumerate() {
        let stock = f.checkout(branch, &format!("{branch}-cold"));
        assert_ne!(
            physical(&stock.join("stable"), 0),
            physical(&prior.join("stable"), 0)
        );
        assert!(f.warm().contains(r#"{"requested_warm":true}"#));
        let oid = f.git(&f.repo, &["rev-parse", branch]);
        assert_eq!(
            fs::read(f.bucket.join("last-built-commit")).unwrap(),
            oid.strip_suffix(b"\n").unwrap()
        );
        let target = f.checkout(branch, &format!("{branch}-hit"));
        hits += 1;
        assert_eq!(
            fs::read_to_string(f.s.home.join("hits"))
                .unwrap()
                .lines()
                .count(),
            hits
        );
        assert_eq!(
            physical(&target.join("stable"), 0),
            physical(&prior.join("stable"), 0)
        );
        assert_eq!(
            physical(&target.join("data"), 128 * 1024),
            physical(&prior.join("data"), 128 * 1024)
        );
        assert_ne!(
            physical(&target.join("data"), 0),
            physical(&prior.join("data"), 0)
        );
        if i == 1 {
            assert_eq!(
                physical(&target.join("data"), 256 * 1024),
                physical(&prior.join("data"), 256 * 1024)
            );
        } else {
            assert_ne!(
                physical(&target.join("data"), 256 * 1024),
                physical(&prior.join("data"), 256 * 1024)
            );
        }
        for name in ["stable", "data", if i == 0 { "kind/leaf" } else { "kind" }] {
            let a = target.join(name);
            let b = stock.join(name);
            assert_eq!(fs::read(&a).unwrap(), fs::read(&b).unwrap());
            assert_eq!(a.metadata().unwrap().mode(), b.metadata().unwrap().mode());
            assert_eq!(a.metadata().unwrap().st_flags(), 0);
        }
        assert_eq!(
            fs::read_link(target.join("link")).unwrap(),
            fs::read_link(stock.join("link")).unwrap()
        );
        assert_eq!(
            f.git(&target, &["ls-files", "--stage"]),
            f.git(&stock, &["ls-files", "--stage"])
        );
        assert!(f.git(&target, &["status", "--porcelain"]).is_empty());
        // For the next sibling, only the left seed can supply these blocks.
        prior = target;
    }
    let lock = fs::File::open(f.bucket.join("lock")).unwrap();
    lock.lock_exclusive().unwrap();
    assert!(!f
        .command(&f.s.user_cmd())
        .arg("clear-seeds")
        .status()
        .unwrap()
        .success());
    assert_eq!(f.bundles().len(), 3);
    drop(lock);
    f.clear();
    assert!(!f.bucket.join("last-built-commit").exists());
    write(&prior.join("kind"), "edited!\n");
    write(&prior.join("Case"), "stage\n");
    f.git(&prior, &["add", "Case"]);
    assert_eq!(
        f.git(&prior, &["status", "--porcelain"]),
        b"M  Case\n M kind\n"
    );
}

fn set_flags(path: &Path, flags: u32) {
    let p = std::ffi::CString::new(path.as_os_str().as_encoded_bytes()).unwrap();
    assert_eq!(unsafe { libc::lchflags(p.as_ptr(), flags) }, 0);
}

#[test]
fn incompatible_or_dirty_donor_recovers_to_full_git_warm() {
    for change in [
        "interrupted",
        "attributes",
        "case",
        "content",
        "extra",
        "missing",
        "unsealed",
        "flag",
        "index",
        "hint",
        "config",
        "xattr",
    ] {
        let f = Fixture::new();
        if !f.ready() {
            return;
        }
        let old = f.bundles().pop().unwrap();
        let tree = old.join("tree");
        let file = tree.join("kind");
        // A stopped process left an immutable tree in the reserved build slot.
        let partial = f.bucket.join(".warm-building");
        match change {
            "interrupted" => {
                fs::create_dir(&partial).unwrap();
                fs::set_permissions(&partial, fs::Permissions::from_mode(0o700)).unwrap();
                write(&partial.join("tree/junk"), b"stale");
                set_flags(&partial.join("tree/junk"), libc::UF_IMMUTABLE);
            }
            "attributes" => write(&f.repo.join(".gitattributes"), b"kind text eol=crlf\n"),
            "case" => {
                f.git(&f.repo, &["mv", "Case", "tempCase"]);
                f.git(&f.repo, &["mv", "tempCase", "case"]);
            }
            "content" => {
                set_flags(&file, 0);
                write(&file, b"spoiled\n");
                set_flags(&file, libc::UF_IMMUTABLE);
            }
            "flag" => set_flags(&file, libc::UF_IMMUTABLE | libc::UF_APPEND),
            "unsealed" => set_flags(&file, 0),
            "extra" => {
                set_flags(&tree, 0);
                fs::create_dir(tree.join("extra")).unwrap();
                set_flags(&tree.join("extra"), libc::UF_IMMUTABLE);
                set_flags(&tree, libc::UF_IMMUTABLE);
            }
            "missing" => {
                set_flags(&tree, 0);
                set_flags(&file, 0);
                fs::remove_file(&file).unwrap();
                set_flags(&tree, libc::UF_IMMUTABLE);
            }
            "index" => write(&old.join("index.sha256"), b"broken"),
            "hint" => write(&f.bucket.join("last-built-commit"), b"../bad"),
            "config" => {
                f.git(&f.repo, &["config", "core.autocrlf", "input"]);
            }
            "xattr" => {
                set_flags(&file, 0);
                success(
                    f.s.command("/usr/bin/xattr")
                        .args(["-w", "user.fixture", "yes"])
                        .arg(&file)
                        .output()
                        .unwrap(),
                );
                set_flags(&file, libc::UF_IMMUTABLE);
            }
            _ => unreachable!(),
        }
        write(&f.repo.join("new"), b"new revision");
        f.commit(change);
        let stock = f.checkout("HEAD", "stock");
        assert!(f.ready(), "{change}");
        let target = f.checkout("HEAD", "target");
        assert_eq!(
            fs::read_to_string(f.s.home.join("hits")).unwrap(),
            "seed-hit\n",
            "{change}"
        );
        assert_eq!(
            fs::read(target.join("kind")).unwrap(),
            fs::read(stock.join("kind")).unwrap(),
            "{change}"
        );
        assert_eq!(
            f.git(&target, &["status", "--porcelain", "--ignored"]),
            b"",
            "{change}"
        );
        assert!(!target.join("extra").exists());
        assert!(!partial.exists());
        assert_ne!(
            physical(&target.join("stable"), 0),
            physical(&tree.join("stable"), 0),
            "{change} reused donor"
        );
        if change == "index" {
            // restore the test corruption for public clear's checksum guard.
            let hash = Sha256::digest(fs::read(old.join("index")).unwrap());
            write(&old.join("index.sha256"), format!("{hash:x}"));
        }
        f.clear();
    }
}

#[test]
fn fifth_warm_retains_its_oldest_donor_and_evicts_one_bundle() {
    let f = Fixture::new();
    if !f.ready() {
        return;
    }
    for i in 1..4 {
        write(&f.repo.join("version"), i.to_string());
        f.commit(&i.to_string());
        assert!(f.ready());
    }
    let donor = f
        .bundles()
        .into_iter()
        .find(|p| fs::read(p.join("tree/version")).ok().as_deref() == Some(b"3"))
        .unwrap();
    fs::File::open(&donor)
        .unwrap()
        .set_modified(std::time::UNIX_EPOCH + std::time::Duration::from_secs(100_000))
        .unwrap();
    write(&f.repo.join("version"), b"4");
    f.commit("4");
    assert!(f.ready());
    assert_eq!(f.bundles().len(), 4);
    assert!(donor.exists());
    let target = f.checkout("HEAD", "fourth");
    assert_eq!(
        physical(&target.join("stable"), 0),
        physical(&donor.join("tree/stable"), 0)
    );
    f.clear();
}

#[test]
fn killed_warmer_cannot_redirect_its_orphan_git_into_the_retry() {
    use std::os::unix::fs::OpenOptionsExt;
    use std::process::Stdio;
    use std::time::{Duration, Instant};

    let f = Fixture::new();
    if !f.ready() {
        return;
    }
    f.clear();
    let gate = &f.s.home;
    for name in ["old", "new"] {
        success(
            f.s.command("/usr/bin/mkfifo")
                .arg(gate.join(format!("{name}.trace")))
                .output()
                .unwrap(),
        );
    }
    // Block the real Git inside trace2 initialization before checkout-index
    // opens the working tree. The marker contains its actual PID and operands.
    let wrapper = f.s.stubs.join("git");
    write(
        &wrapper,
        br#"#!/bin/sh
case " $* " in
  *" checkout-index --all "*)
    if mkdir "$HOME/claim" 2>/dev/null; then n=old; else n=new; fi
    GIT_TRACE2_EVENT="$HOME/$n.trace" "$ANTON_TEST_GIT" "$@" &
    pid=$!
    printf '%s\n%s\n' "$pid" "$GIT_WORK_TREE" > "$HOME/$n.pending"
    mv "$HOME/$n.pending" "$HOME/$n.started"
    wait "$pid"
    code=$?
    printf '%s\n' "$code" > "$HOME/$n.exit"
    exit "$code";;
esac
exec "$ANTON_TEST_GIT" "$@"
"#,
    );
    fs::set_permissions(&wrapper, fs::Permissions::from_mode(0o755)).unwrap();
    let start = || {
        f.command(&f.s.user_cmd())
            .arg("warm")
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap()
    };
    let poll = |path: &Path| {
        let deadline = Instant::now() + Duration::from_secs(10);
        loop {
            if let Ok(s) = fs::read_to_string(path) {
                if !s.is_empty() {
                    return s;
                }
            }
            assert!(Instant::now() < deadline, "waiting for {}", path.display());
            std::thread::sleep(Duration::from_millis(10));
        }
    };
    let stage_path = |which: &str| {
        let started = poll(&gate.join(format!("{which}.started")));
        let (pid, path) = started.trim_end().split_once('\n').unwrap();
        let args = success(
            f.s.command("/bin/ps")
                .args(["-p", pid, "-o", "command="])
                .output()
                .unwrap(),
        );
        assert!(String::from_utf8_lossy(&args.stdout).contains("checkout-index"));
        PathBuf::from(path)
    };
    let release = |which: &str| {
        let _reader = fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK)
            .open(gate.join(format!("{which}.trace")))
            .unwrap();
        poll(&gate.join(format!("{which}.exit")))
    };
    let mut initial = start();
    let old = stage_path("old");
    initial.kill().unwrap();
    initial.wait().unwrap();

    // Use a different tracked path set in the replacement, so stray writes
    // from the superseded index would be visible even after a clean Git exit.
    write(&f.repo.join("replacement"), "second revision");
    f.commit("second");
    let mut retry = start();
    let new = stage_path("new");
    let disjoint = old != new && !old.exists() && new.is_dir();
    let old_status = release("old");
    let new_status = release("new");
    assert!(retry.wait().unwrap().success());
    assert!(disjoint, "the two Git children shared a namespace");
    assert_ne!(old_status.trim(), "0");
    assert_eq!(new_status.trim(), "0");
    assert_eq!(f.bundles().len(), 1);
    let target = f.checkout("HEAD", "delivered");
    assert_eq!(
        fs::read_to_string(f.s.home.join("hits")).unwrap(),
        "seed-hit\n"
    );
    assert_eq!(
        fs::read(target.join("replacement")).unwrap(),
        b"second revision"
    );
    assert!(f
        .git(&target, &["status", "--porcelain", "--ignored"])
        .is_empty());
    assert!(!old.exists() && !new.exists());
    f.clear();
}
