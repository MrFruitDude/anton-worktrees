use std::ffi::{OsStr, OsString};
use std::fs;
use std::os::unix::ffi::OsStringExt;
use std::os::unix::fs::{symlink, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Output};

const BINARY: &str = env!("CARGO_BIN_EXE_strata-worktrees");

struct Fixture {
    temp: tempfile::TempDir,
    home: PathBuf,
    shim: PathBuf,
    path: OsString,
}

impl Fixture {
    fn new() -> Self {
        let parent = std::env::var_os("READY_TEST_TMP")
            .or_else(|| std::env::var_os("HOME"))
            .unwrap();
        let temp = tempfile::tempdir_in(parent).unwrap();
        let home = temp.path().join("home");
        fs::create_dir(&home).unwrap();
        let bin = temp.path().join("with spaces");
        fs::create_dir(&bin).unwrap();
        let shim = bin.join("git");
        symlink(BINARY, &shim).unwrap();
        let native_path = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"];
        let path =
            std::env::join_paths(std::iter::once(bin.as_path()).chain(native_path.map(Path::new)))
                .unwrap();
        Self {
            temp,
            home,
            shim,
            path,
        }
    }

    fn cmd(&self, program: impl AsRef<OsStr>) -> Command {
        let mut cmd = Command::new(program);
        cmd.env_clear()
            .env("HOME", &self.home)
            .env("PATH", &self.path)
            .env("LANG", "C")
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("STRATA_TRACE", self.home.join("hits"))
            .current_dir(self.temp.path());
        cmd
    }
}

fn ok(cmd: &mut Command) -> Output {
    let result = cmd.output().unwrap();
    assert!(
        result.status.success(),
        "{cmd:?}: {}",
        String::from_utf8_lossy(&result.stderr)
    );
    result
}

#[test]
fn plain_git_forwards_bytes_status_and_environment_without_touching_home() {
    let f = Fixture::new();
    let stub = f.temp.path().join("native");
    fs::create_dir(&stub).unwrap();
    let real = stub.join("git");
    fs::write(
        &real,
        b"#!/bin/sh\nprintf '%s\\0' \"$@\"\nprintf '%s' \"$EXAMPLE\" >&2\nexit 23\n",
    )
    .unwrap();
    fs::set_permissions(real, fs::Permissions::from_mode(0o755)).unwrap();
    let path = std::env::join_paths([f.shim.parent().unwrap(), &stub]).unwrap();
    let invalid = OsString::from_vec(vec![b'x', 0xfe]);
    let output = f
        .cmd(&f.shim)
        .args([OsStr::new("diff"), &invalid])
        .env_remove("HOME")
        .env("PATH", path)
        .env("EXAMPLE", "forwarded")
        .output()
        .unwrap();
    assert_eq!(output.status.code(), Some(23));
    assert_eq!(output.stdout, b"diff\0x\xfe\0");
    assert_eq!(output.stderr, b"forwarded");
    assert!(!f.temp.path().join(".local").exists());
}

#[test]
fn registered_checkouts_work_with_native_git_and_keep_independent_bytes() {
    let f = Fixture::new();
    let repo = f.temp.path().join("main");
    let target = f.temp.path().join("new-worktree-root/project/linked");
    let git = |dir: &Path| {
        let mut command = f.cmd(&f.shim);
        command.arg("-C").arg(dir);
        command
    };
    ok(f.cmd(&f.shim).args(["init", "-q", "-b", "main"]).arg(&repo));
    let mut bytes = vec![42u8; 256 * 1024];
    fs::write(repo.join("file"), &bytes).unwrap();
    fs::set_permissions(repo.join("file"), fs::Permissions::from_mode(0o755)).unwrap();
    symlink("file", repo.join("link")).unwrap();
    // Exercise the count that formerly selected a separate Btrfs subvolume.
    for i in 0..385 {
        fs::write(repo.join(format!("extra-{i}")), b"text").unwrap();
    }
    ok(git(&repo).args(["add", "."]));
    ok(git(&repo).args([
        "-c",
        "user.name=Test",
        "-c",
        "user.email=a@example.invalid",
        "commit",
        "-qm",
        "fixture",
    ]));
    ok(f.cmd(BINARY).arg("register").arg(&repo));
    let warm = ok(f.cmd(BINARY).arg("warm"));
    let ready = String::from_utf8(warm.stdout).unwrap().contains("true");
    if std::env::var_os("STRATA_REQUIRE_NATIVE").is_some() {
        assert!(ready, "expected filesystem acceleration");
    }
    fs::write(repo.join("file"), b"dirty main checkout").unwrap();
    ok(git(&repo)
        .args([
            "worktree", "add", "--lock", "--reason", "busy", "--detach", "--",
        ])
        .arg(&target)
        .arg("HEAD"));
    assert_eq!(f.home.join("hits").exists(), ready);
    assert_eq!(fs::read(target.join("file")).unwrap(), bytes);
    assert_eq!(
        fs::read_link(target.join("link")).unwrap(),
        Path::new("file")
    );
    assert_eq!(
        fs::metadata(target.join("file"))
            .unwrap()
            .permissions()
            .mode()
            & 0o111,
        0o111
    );
    assert!(ok(git(&target).args(["status", "--porcelain"]))
        .stdout
        .is_empty());
    let link = repo.join("external-hard-link");
    fs::hard_link(target.join("extra-0"), &link).unwrap();
    fs::remove_file(link).unwrap();
    bytes[7] = 12;
    fs::write(target.join("file"), &bytes).unwrap();
    ok(git(&target).args(["add", "file"]));
    assert_eq!(
        ok(git(&target).args(["diff", "--cached", "--name-only"])).stdout,
        b"file\n"
    );
    assert_eq!(fs::read(repo.join("file")).unwrap(), b"dirty main checkout");
    ok(git(&repo).args(["worktree", "unlock"]).arg(&target));
    let moved = f.temp.path().join("moved");
    ok(git(&repo)
        .args(["worktree", "move"])
        .arg(&target)
        .arg(&moved));
    assert_eq!(fs::read(moved.join("file")).unwrap(), bytes);
    ok(f.cmd(BINARY).arg("clear-seeds"));
    // Deleting a cached seed must leave every clone usable.
    assert_eq!(fs::read(moved.join("file")).unwrap(), bytes);
    ok(git(&repo)
        .args(["worktree", "remove", "--force"])
        .arg(&moved));
    ok(git(&repo).args(["worktree", "prune"]));
    assert!(!moved.exists());
}

#[test]
fn post_checkout_hooks_and_unsupported_options_run_once_in_native_git() {
    let f = Fixture::new();
    let repo = f.temp.path().join("repo");
    let first = f.temp.path().join("first");
    let second = f.temp.path().join("second");
    ok(f.cmd(&f.shim).args(["init", "-q", "-b", "main"]).arg(&repo));
    fs::write(repo.join("f"), b"versioned").unwrap();
    ok(f.cmd(&f.shim).arg("-C").arg(&repo).args(["add", "."]));
    ok(f.cmd(&f.shim).arg("-C").arg(&repo).args([
        "-c",
        "user.name=Test",
        "-c",
        "user.email=a@example.invalid",
        "commit",
        "-qm",
        "fixture",
    ]));
    ok(f.cmd(BINARY).arg("register").arg(&repo));
    ok(f.cmd(BINARY).arg("warm"));
    let hook = repo.join(".git/hooks/post-checkout");
    fs::write(
        &hook,
        "#!/bin/sh\nprintf '%s\\n' \"$3\" >> \"$HOME/events\"\nexit 18\n",
    )
    .unwrap();
    fs::set_permissions(&hook, fs::Permissions::from_mode(0o755)).unwrap();
    for (target, options) in [
        (&first, vec!["--detach"]),
        (&second, vec!["-b", "ordinary-branch"]),
    ] {
        let result = f
            .cmd(&f.shim)
            .arg("-C")
            .arg(&repo)
            .args(["worktree", "add"])
            .args(options)
            .arg(target)
            .arg("HEAD")
            .output()
            .unwrap();
        assert_eq!(
            result.status.code(),
            Some(18),
            "{}",
            String::from_utf8_lossy(&result.stderr)
        );
        assert_eq!(fs::read(target.join("f")).unwrap(), b"versioned");
    }
    assert!(!f.home.join("hits").exists());
    assert_eq!(fs::read(f.home.join("events")).unwrap(), b"1\n1\n");
    ok(f.cmd(BINARY).arg("clear-seeds"));
}

#[cfg(target_os = "linux")]
#[test]
fn periodic_maintenance_discovers_an_existing_worktree_without_the_git_shim() {
    let f = Fixture::new();
    let root = f.temp.path().join("watched");
    fs::create_dir(&root).unwrap();
    let repo = root.join("source");
    let group = root.join("clients");
    let linked = group.join("a");
    fs::create_dir(&group).unwrap();
    ok(f.cmd("/usr/bin/git").args(["init", "-q"]).arg(&repo));
    ok(f.cmd("/usr/bin/git").arg("-C").arg(&repo).args([
        "-c",
        "user.name=Test",
        "-c",
        "user.email=a@example.invalid",
        "commit",
        "--allow-empty",
        "-qm",
        "initial",
    ]));
    ok(f.cmd("/usr/bin/git")
        .arg("-C")
        .arg(&repo)
        .args(["worktree", "add", "--detach"])
        .arg(&linked));
    ok(f.cmd(BINARY).arg("watch").arg(&root));
    ok(f.cmd(BINARY).arg("maintain"));
    let list: serde_json::Value =
        serde_json::from_slice(&ok(f.cmd(BINARY).arg("status")).stdout).unwrap();
    if std::env::var_os("STRATA_REQUIRE_NATIVE").is_some() {
        assert_eq!(
            list["registered"][repo.join(".git").to_str().unwrap()],
            repo.to_str().unwrap(),
            "{list}"
        );
    }
}

#[cfg(target_os = "linux")]
#[test]
fn registered_maintenance_observes_live_git_worktrees_and_overrides() {
    let f = Fixture::new();
    let repo = f.temp.path().join("repo");
    let linked = f.temp.path().join("detached");
    let other = f.temp.path().join("other");
    let state = f.home.join(".local/share/strata-worktrees");
    let git = |dir: &Path| {
        let mut command = f.cmd("/usr/bin/git");
        command.arg("-C").arg(dir);
        command
    };
    let init = |dir: &Path| {
        fs::create_dir(dir).unwrap();
        ok(git(dir).args(["init", "-q"]));
        fs::write(dir.join("file"), vec![42u8; 16 * 1024]).unwrap();
        ok(git(dir).args(["add", "file"]));
        ok(git(dir).args([
            "-c",
            "user.name=Test",
            "-c",
            "user.email=a@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ]));
    };
    let maintain = || ok(f.cmd(BINARY).arg("maintain"));
    let report =
        |output: &Output| serde_json::from_slice::<serde_json::Value>(&output.stdout).unwrap();
    init(&repo);
    init(&other);
    ok(f.cmd(BINARY).arg("register").arg(&repo));
    let idle = report(&maintain());
    if idle["status"].as_str().unwrap().starts_with("unsupported") {
        assert!(
            std::env::var_os("STRATA_REQUIRE_NATIVE").is_none(),
            "{idle}"
        );
        return;
    }
    assert_eq!(idle["status"], "idle");
    assert_eq!(idle["worktrees"], 1);
    assert_eq!(idle["reindexed_worktrees"], 0);

    let common = repo.join(".git");
    let cache = strata_worktrees::registry::cache(&state, &common);
    assert!(!cache.join("dedup").exists());
    let overridden = ok(f
        .cmd(BINARY)
        .arg("maintain")
        .env("GIT_DIR", other.join(".git"))
        .env("GIT_WORK_TREE", &repo));
    assert!(overridden.stdout.is_empty());
    assert!(overridden.stderr.is_empty());

    ok(git(&repo)
        .args(["worktree", "add", "-q", "--detach"])
        .arg(&linked));
    let next = report(&maintain());
    assert_eq!(next["worktrees"], 2);
    assert_eq!(next["reindexed_worktrees"], 2);
    assert_eq!(next["status"], "complete");
    assert!(cache.join("dedup").exists());

    let queued = cache.join("requested.json");
    fs::write(&queued, br#"{"ref":"HEAD","git":"/usr/bin/git"}"#).unwrap();
    let warmed = maintain();
    let lines: Vec<_> = String::from_utf8_lossy(&warmed.stdout)
        .lines()
        .map(|line| serde_json::from_str::<serde_json::Value>(line).unwrap())
        .collect();
    assert_eq!(lines.len(), 2, "{warmed:?}");
    assert_eq!(lines[0]["requested_warm"], true);
    assert!(!queued.exists());
    assert_eq!(lines[1]["worktrees"], 2);
    assert_eq!(lines[1]["status"], "idle");
    ok(f.cmd(BINARY).arg("clear-seeds"));

    ok(f.cmd(BINARY).arg("unregister").arg(&repo));
    assert!(maintain().stdout.is_empty());
    ok(f.cmd(BINARY).arg("register").arg(&repo));
    fs::rename(&repo, f.temp.path().join("retired")).unwrap();
    ok(git(&other)
        .args(["worktree", "add", "-q", "--detach"])
        .arg(&repo));
    let replaced = maintain();
    assert!(replaced.stdout.is_empty());
    assert!(replaced.stderr.is_empty());
}

#[test]
fn native_publication_keeps_blank_stats_for_later_git_overrides() {
    use std::fs::{FileTimes, OpenOptions};
    use std::io::Write;

    let f = Fixture::new();
    let repo = f.temp.path().join("source");
    let target = f.temp.path().join("managed");
    let git = |dir: &Path| {
        let mut command = f.cmd(&f.shim);
        command.arg("-C").arg(dir).env("GIT_OPTIONAL_LOCKS", "0");
        command
    };
    ok(f.cmd(&f.shim).args(["init", "-q", "-b", "main"]).arg(&repo));
    fs::write(repo.join("watched"), b"unchanged").unwrap();
    fs::write(repo.join("unrelated"), b"original").unwrap();
    symlink("watched", repo.join("sym")).unwrap();
    ok(git(&repo).args(["add", "."]));
    ok(git(&repo).args([
        "-c",
        "user.name=Test",
        "-c",
        "user.email=a@example.invalid",
        "commit",
        "-qm",
        "fixture",
    ]));
    ok(f.cmd(BINARY).arg("register").arg(&repo));
    let warm = ok(f.cmd(BINARY).arg("warm"));
    let ready = String::from_utf8(warm.stdout).unwrap().contains("true");
    if !ready && std::env::var_os("STRATA_REQUIRE_NATIVE").is_none() {
        return;
    }
    assert!(ready, "expected filesystem acceleration");
    ok(git(&repo)
        .args(["worktree", "add", "--detach", "--"])
        .arg(&target)
        .arg("HEAD"));
    assert_eq!(fs::read(f.home.join("hits")).unwrap(), b"seed-hit\n");

    let debug = ok(git(&target).args(["ls-files", "--debug", "--", "watched"]));
    let entry = String::from_utf8(debug.stdout).unwrap();
    assert!(entry.contains("ctime: 0:0\n"));
    assert!(entry.contains("mtime: 0:0\n"));

    fs::write(target.join("unrelated"), b"staged change").unwrap();
    ok(git(&target).args(["-c", "core.checkStat=minimal", "add", "--", "unrelated"]));
    let path = target.join("watched");
    let mtime = fs::metadata(&path).unwrap().modified().unwrap();
    let mut watched = OpenOptions::new().write(true).open(&path).unwrap();
    watched.write_all(b"X").unwrap();
    watched
        .set_times(FileTimes::new().set_modified(mtime))
        .unwrap();
    assert_eq!(fs::metadata(&path).unwrap().modified().unwrap(), mtime);
    for config in ["core.trustctime=false", "core.checkStat=minimal"] {
        let status = ok(git(&target).args(["-c", config, "status", "--porcelain"]));
        assert_eq!(status.stdout, b"M  unrelated\n M watched\n");
    }
    ok(f.cmd(BINARY).arg("clear-seeds"));
}

#[cfg(target_os = "macos")]
#[test]
fn failed_apfs_preparation_falls_back_once_without_leaking_a_registration() {
    let f = Fixture::new();
    let repo = f.temp.path().join("repo");
    let target = f.temp.path().join("checkout");
    let git = |directory: &Path| {
        let mut cmd = f.cmd(&f.shim);
        cmd.arg("-C").arg(directory);
        cmd
    };
    ok(f.cmd(&f.shim).args(["init", "-qb", "main"]).arg(&repo));
    for i in 0..8 {
        let directory = repo.join(format!("group{i}"));
        fs::create_dir(&directory).unwrap();
        fs::write(directory.join("file"), format!("tracked {i}")).unwrap();
    }
    ok(git(&repo).args(["add", "."]));
    ok(git(&repo).args([
        "-c",
        "user.name=Test",
        "-c",
        "user.email=t@example.invalid",
        "commit",
        "-qm",
        "fixture",
    ]));
    ok(f.cmd(BINARY).arg("register").arg(&repo));
    let warm = ok(f.cmd(BINARY).arg("warm"));
    if !String::from_utf8(warm.stdout).unwrap().contains("true") {
        assert!(std::env::var_os("STRATA_REQUIRE_NATIVE").is_none());
        return;
    }

    let lib = f.temp.path().join("fail-apfs.dylib");
    let source = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/fail_apfs.c");
    ok(Command::new("/usr/bin/cc")
        .args(["-O2", "-dynamiclib"])
        .arg(source)
        .arg("-o")
        .arg(&lib));
    let native = [
        "/opt/homebrew/bin/git",
        "/usr/local/bin/git",
        "/usr/bin/git",
    ]
    .into_iter()
    .map(Path::new)
    .find(|p| p.is_file())
    .unwrap();
    for syscall in ["getattrlistbulk", "setattrlist"] {
        let mark = f.temp.path().join(syscall);
        ok(f.cmd(BINARY)
            .arg("dispatch")
            .arg(native)
            .arg("-C")
            .arg(&repo)
            .args(["worktree", "add", "--detach"])
            .arg(&target)
            .arg("HEAD")
            .env("DYLD_INSERT_LIBRARIES", &lib)
            .env("ANTON_FAULT_BINARY", "strata-worktrees")
            .env("ANTON_FAULT_SYSCALL", syscall)
            .env("ANTON_FAULT_MARK", &mark));
        assert_eq!(fs::read_to_string(mark).unwrap(), syscall);
        assert!(!f.home.join("hits").exists());
        for i in 0..8 {
            assert_eq!(
                fs::read_to_string(target.join(format!("group{i}/file"))).unwrap(),
                format!("tracked {i}")
            );
        }
        assert!(ok(git(&target).args(["status", "--porcelain"]))
            .stdout
            .is_empty());
        ok(git(&repo).args(["worktree", "remove"]).arg(&target));
        let listed = ok(git(&repo).args(["worktree", "list", "--porcelain"]));
        assert_eq!(
            String::from_utf8(listed.stdout)
                .unwrap()
                .lines()
                .filter(|l| l.starts_with("worktree "))
                .count(),
            1
        );
        assert!(!fs::read_dir(f.temp.path()).unwrap().any(|e| e
            .unwrap()
            .file_name()
            .to_string_lossy()
            .starts_with(".strata-worktree-")));
    }
    ok(f.cmd(BINARY).arg("clear-seeds"));
}
