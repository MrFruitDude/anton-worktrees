use std::ffi::OsString;
use std::fs;
use std::io::Read;
use std::os::unix::fs::{symlink, MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Output};

const CLI: &str = env!("CARGO_BIN_EXE_strata-worktrees");
const LABEL: &str = "io.github.strata-worktrees.maintenance";

struct Sandbox {
    _tmp: tempfile::TempDir,
    home: PathBuf,
    state: PathBuf,
    stubs: PathBuf,
}

fn write(path: &Path, data: impl AsRef<[u8]>) {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, data).unwrap();
}

fn success(output: Output) -> Output {
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    output
}

impl Sandbox {
    fn new() -> Self {
        Self::with_temp(tempfile::tempdir().unwrap())
    }
    fn with_temp(tmp: tempfile::TempDir) -> Self {
        let home = tmp.path().join("test home");
        let state = home.join("state eq=%n &<'\" > \\ ${USER} $(touch PWNED) [x]*");
        let stubs = tmp.path().join("stubs");
        fs::create_dir(&home).unwrap();
        for (name, script) in [
            (
                "systemctl",
                r#"#!/bin/sh
printf '%s\n' "$*" >> "$HOME/calls"
test "$1" = --user || exit 80
shift
test "$1" != "$FAIL_CMD" || exit 19
case "$1" in
  show)
    for unit do :; done
    path="$HOME/.config/systemd/user/$unit"
    if test -e "$HOME/foreign"; then path="$HOME/foreign"; fi
    if test -f "$path"; then printf 'LoadState=loaded\nFragmentPath=%s\n' "$path"
    else printf 'LoadState=not-found\nFragmentPath=\n'; exit 4; fi ;;
  daemon-reload|enable|start|disable|stop) ;;
  *) exit 82 ;;
esac
"#,
            ),
            (
                "launchctl",
                r#"#!/bin/sh
printf '%s\n' "$*" >> "$HOME/calls"
test "$1" != "$FAIL_CMD" || exit 19
case "$1" in
  print)
    if test -f "$HOME/foreign"; then printf ' path = %s/foreign\n' "$HOME"
    elif test -f "$HOME/loaded"; then cat "$HOME/loaded"
    else echo 'Could not find service' >&2; exit 113; fi ;;
  bootstrap) test -f "$3" && printf ' path = %s\n' "$3" > "$HOME/loaded" ;;
  bootout) rm "$HOME/loaded" ;;
  *) exit 82 ;;
esac
"#,
            ),
        ] {
            let tool = stubs.join(name);
            write(&tool, script);
            fs::set_permissions(tool, fs::Permissions::from_mode(0o755)).unwrap();
        }
        Self {
            _tmp: tmp,
            home,
            state,
            stubs,
        }
    }
    fn path(&self) -> OsString {
        std::env::join_paths([
            self.stubs.as_path(),
            Path::new("/usr/bin"),
            Path::new("/bin"),
        ])
        .unwrap()
    }
    fn command(&self, executable: impl AsRef<Path>) -> Command {
        let mut cmd = Command::new(executable.as_ref());
        cmd.env_clear()
            .current_dir(&self.home)
            .env("PATH", self.path())
            .env("HOME", &self.home)
            .env("SHELL", "/bin/bash")
            .env("STRATA_HOME", &self.state);
        cmd
    }
    fn cli(&self, action: &str) -> Command {
        let mut c = self.command(CLI);
        c.arg(action);
        c
    }
    fn run(&self, action: &str) {
        success(self.cli(action).output().unwrap());
    }
    fn fails(&self, action: &str) {
        assert!(
            !self.cli(action).output().unwrap().status.success(),
            "{action} unexpectedly succeeded"
        );
    }
    fn user_cmd(&self) -> PathBuf {
        self.home.join(".local/bin/strata-worktrees")
    }
    fn service(&self) -> PathBuf {
        if cfg!(target_os = "macos") {
            self.home
                .join(format!("Library/LaunchAgents/{LABEL}.plist"))
        } else {
            self.home
                .join(".config/systemd/user/strata-worktrees.service")
        }
    }
    fn calls(&self) -> String {
        fs::read_to_string(self.home.join("calls")).unwrap_or_default()
    }
    fn reset_calls(&self) {
        fs::write(self.home.join("calls"), "").unwrap();
    }
    fn assert_probes_only(&self) {
        assert!(
            self.calls()
                .lines()
                .all(|s| s.starts_with("--user show ") || s.starts_with("print ")),
            "{}",
            self.calls()
        );
    }
}

#[test]
fn service_uses_installed_binary_with_literal_paths_and_retryable_stop() {
    let s = Sandbox::new();
    let git_dir = s.home.join("git %n $\"\\&< dir");
    fs::create_dir(&git_dir).unwrap();
    symlink("/usr/bin/git", git_dir.join("git")).unwrap();
    let search = std::env::join_paths([
        s.stubs.as_path(),
        &git_dir,
        Path::new("/usr/bin"),
        Path::new("/bin"),
    ])
    .unwrap();
    success(s.cli("install").env("PATH", search).output().unwrap());
    let exe = s.state.join("current/strata-worktrees");
    let path = format!("{}:/usr/bin:/bin:/usr/sbin:/sbin", git_dir.display());
    #[cfg(not(target_os = "macos"))]
    {
        let unit = fs::read_to_string(s.service()).unwrap();
        let escaped = |s: &str| {
            s.replace('\\', "\\\\")
                .replace('"', "\\\"")
                .replace('%', "%%")
        };
        assert_eq!(
            unit.lines().find(|s| s.starts_with("ExecStart=")).unwrap(),
            format!(
                "ExecStart=:/bin/sh -c 'exec \"$@\"' sh \"{}\" maintain",
                escaped(exe.to_str().unwrap())
            )
        );
        assert!(unit.contains(&format!(
            "Environment=\"STRATA_HOME={}\" \"PATH={}\"\n",
            escaped(s.state.to_str().unwrap()),
            escaped(&path)
        )));
        assert!(s.calls().ends_with("--user daemon-reload\n--user enable --now strata-worktrees.timer\n--user start strata-worktrees.service\n"));
        assert!(fs::read_to_string(s.service().with_extension("timer"))
            .unwrap()
            .contains("OnUnitInactiveSec=15min"));
    }
    #[cfg(target_os = "macos")]
    {
        let data = success(
            s.command("/usr/bin/plutil")
                .args(["-convert", "json", "-o", "-", "--"])
                .arg(s.service())
                .output()
                .unwrap(),
        );
        let doc: serde_json::Value = serde_json::from_slice(&data.stdout).unwrap();
        assert_eq!(
            doc["ProgramArguments"],
            serde_json::json!([exe, "maintain"])
        );
        assert_eq!(
            doc["EnvironmentVariables"],
            serde_json::json!({"STRATA_HOME":s.state,"PATH":path})
        );
        assert_eq!(doc["StartInterval"], 900);
        assert!(s.calls().contains("bootstrap "));
    }
    success(s.command(exe).arg("maintain").output().unwrap());
    let failures: &[&str] = if cfg!(target_os = "macos") {
        &["bootout"]
    } else {
        &["stop", "daemon-reload"]
    };
    for failed in failures {
        assert!(!s
            .cli("uninstall")
            .env("FAIL_CMD", failed)
            .output()
            .unwrap()
            .status
            .success());
        assert!(s.service().is_file() && s.user_cmd().is_file());
    }
    s.run("uninstall");
    assert!(!s.service().exists() && !s.user_cmd().is_symlink());
    s.reset_calls();
    s.run("uninstall");
    assert!(s.calls().is_empty());
}

#[test]
fn shell_roundtrip_preserves_dotfiles_and_precedence() {
    let s = Sandbox::new();
    s.fails("enable-shell");
    s.run("install");
    let profile = s.home.join(".bash_login");
    let rc = s.home.join(".bashrc");
    let original = b"# private profile \xff\n# no trailing newline";
    write(&profile, original);
    write(&rc, original);
    write(&s.home.join(".profile"), b"unselected");
    fs::set_permissions(&profile, fs::Permissions::from_mode(0o640)).unwrap();
    let meta = fs::metadata(&profile).unwrap();
    s.run("enable-shell");
    let enabled = fs::read(&profile).unwrap();
    s.run("enable-shell");
    assert_eq!(fs::read(&profile).unwrap(), enabled);
    assert_eq!(fs::read(&rc).unwrap(), enabled);
    assert_eq!(fs::read(s.home.join(".profile")).unwrap(), b"unselected");
    let output = success(
        s.command("/bin/bash")
            .args([
                "--noprofile",
                "--norc",
                "-c",
                ". \"$HOME/.bash_login\"; . \"$HOME/.bashrc\"; printf '%s' \"$PATH\"",
            ])
            .output()
            .unwrap(),
    );
    let expected = std::env::join_paths(
        std::iter::once(s.state.join("bin")).chain(std::env::split_paths(&s.path())),
    )
    .unwrap();
    assert_eq!(output.stdout, expected.as_encoded_bytes());
    assert!(!s.home.join("PWNED").exists());
    // Removal preserves the user's edits made after enrollment.
    let mut newer = enabled.clone();
    newer.extend_from_slice(b"# later\n");
    fs::write(&rc, newer).unwrap();
    s.run("disable-shell");
    assert_eq!(fs::read(&profile).unwrap(), original);
    assert_eq!(
        fs::read(&rc).unwrap(),
        [&original[..], b"# later\n"].concat()
    );
    let after = fs::metadata(&profile).unwrap();
    assert_eq!((after.ino(), after.mode()), (meta.ino(), meta.mode()));
    write(&s.home.join(".bash_profile"), b"preferred");
    s.run("enable-shell");
    assert_eq!(fs::read(&profile).unwrap(), original);
    assert!(fs::read_to_string(s.home.join(".bash_profile"))
        .unwrap()
        .contains("# strata-worktrees user PATH"));
    s.run("disable-shell");
    let dot = s.home.join("zsh options");
    fs::create_dir(&dot).unwrap();
    for action in ["enable-shell", "disable-shell"] {
        success(
            s.cli(action)
                .env("SHELL", "/bin/zsh")
                .env("ZDOTDIR", &dot)
                .output()
                .unwrap(),
        );
        for name in [".zprofile", ".zshrc"] {
            assert_eq!(
                fs::read_to_string(dot.join(name))
                    .unwrap()
                    .contains("# strata-worktrees user PATH"),
                action == "enable-shell"
            );
            assert!(!s.home.join(name).exists());
        }
    }
}

#[test]
fn malformed_or_unreadable_profile_never_truncates_or_partially_edits() {
    let s = Sandbox::new();
    s.run("install");
    let profile = s.home.join(".profile");
    let rc = s.home.join(".bashrc");
    write(&profile, b"# login\n");
    for lines in [
        "before\n# strata-worktrees user PATH\nkeep\n",
        "# end strata-worktrees\nkeep\n",
        "# strata-worktrees user PATH\ncustom\n# end strata-worktrees\nkeep\n",
    ] {
        write(&rc, lines);
        for action in ["enable-shell", "disable-shell", "uninstall"] {
            s.fails(action);
        }
        assert_eq!(fs::read_to_string(&rc).unwrap(), lines);
        assert_eq!(fs::read(&profile).unwrap(), b"# login\n");
        assert!(s.user_cmd().is_file() && s.service().is_file());
    }
    if unsafe { libc::getuid() } != 0 {
        write(&rc, b"# private\n");
        fs::set_permissions(&rc, fs::Permissions::from_mode(0o000)).unwrap();
        s.fails("enable-shell");
        fs::set_permissions(&rc, fs::Permissions::from_mode(0o600)).unwrap();
        assert_eq!(fs::read(&rc).unwrap(), b"# private\n");
        assert_eq!(fs::read(&profile).unwrap(), b"# login\n");
    }
    fs::remove_file(&rc).unwrap();
    symlink(&profile, &rc).unwrap();
    s.fails("enable-shell");
    assert!(rc.is_symlink());
    assert_eq!(fs::read(&profile).unwrap(), b"# login\n");
}

#[test]
fn collisions_preserve_foreign_links_services_and_release() {
    let mut s = Sandbox::new();
    let cmd = s.user_cmd();
    fs::create_dir_all(cmd.parent().unwrap()).unwrap();
    let foreign = s.home.join("missing target");
    symlink(&foreign, &cmd).unwrap();
    s.fails("install");
    s.fails("uninstall");
    assert_eq!(fs::read_link(&cmd).unwrap(), foreign);
    assert!(s.calls().is_empty());
    fs::remove_file(&cmd).unwrap();
    fs::create_dir_all(s.state.join("bin")).unwrap();
    fs::set_permissions(&s.state, fs::Permissions::from_mode(0o700)).unwrap();
    let adapter = s.state.join("bin/git");
    symlink(&foreign, &adapter).unwrap();
    s.fails("install");
    s.fails("uninstall");
    assert_eq!(fs::read_link(&adapter).unwrap(), foreign);
    fs::remove_file(adapter).unwrap();
    symlink(&foreign, s.state.join("current")).unwrap();
    s.fails("install");
    assert_eq!(fs::read_link(s.state.join("current")).unwrap(), foreign);
    fs::remove_file(s.state.join("current")).unwrap();
    let service = s.service();
    fs::create_dir_all(service.parent().unwrap()).unwrap();
    symlink(&foreign, &service).unwrap();
    s.fails("install");
    s.fails("uninstall");
    assert_eq!(fs::read_link(&service).unwrap(), foreign);
    fs::remove_file(&service).unwrap();
    if cfg!(target_os = "macos") {
        write(&service, format!("<plist version=\"1.0\"><dict><key>Label</key><string>{LABEL}</string><key>ProgramArguments</key><array><string>/bin/true</string></array></dict></plist>"));
    } else {
        write(
            &service,
            "# Managed by strata-worktrees\n[Service]\nExecStart=/bin/true\n",
        );
    }
    let old = fs::read(&service).unwrap();
    s.fails("install");
    s.fails("uninstall");
    assert_eq!(fs::read(&service).unwrap(), old);
    fs::remove_file(&service).unwrap();
    write(&s.home.join("foreign"), "loaded elsewhere");
    s.fails("install");
    s.assert_probes_only();
    fs::remove_file(s.home.join("foreign")).unwrap();
    s.run("install");
    let old = fs::read(&service).unwrap();
    let prev = s.state.clone();
    // The service must establish its own ownership even if the public link is absent.
    fs::remove_file(cmd).unwrap();
    s.state = s.home.join("other state");
    s.reset_calls();
    s.fails("install");
    s.fails("uninstall");
    assert_eq!(fs::read(service).unwrap(), old);
    assert!(prev.join("bin/git").is_file());
    assert!(!s.state.join("current").exists());
    s.assert_probes_only();
}

#[test]
fn migration_switches_complete_release_and_keeps_legacy_user_links() {
    let mut s = Sandbox::new();
    s.state = s.home.join("legacy state");
    let release = s.state.join("versions/0123456789abcdef");
    for name in ["strata.py", "git"] {
        write(&release.join(name), b"previous release");
    }
    fs::set_permissions(&s.state, fs::Permissions::from_mode(0o700)).unwrap();
    let current = s.state.join("current");
    symlink(&release, &current).unwrap();
    let cmd = s.user_cmd();
    let adapter = s.state.join("bin/git");
    for (link, dest) in [(&cmd, "strata.py"), (&adapter, "git")] {
        fs::create_dir_all(link.parent().unwrap()).unwrap();
        symlink(current.join(dest), link).unwrap();
    }
    #[cfg(not(target_os = "macos"))]
    {
        let service=format!("# Managed by strata-worktrees\n[Unit]\nDescription=Strata Git worktree maintenance\n[Service]\nType=oneshot\nExecStart=\"/usr/bin/python3\" \"{}/current/strata.py\" maintain\nEnvironment=\"STRATA_HOME={}\" \"PATH=/usr/bin:/bin\"\nNice=15\nIOSchedulingClass=idle\n",s.state.display(),s.state.display());
        write(&s.service(), service);
        write(&s.service().with_extension("timer"), "# Managed by strata-worktrees\n[Unit]\nDescription=Periodic Git worktree maintenance\n[Timer]\nOnStartupSec=1min\nOnUnitInactiveSec=15min\n[Install]\nWantedBy=timers.target\n");
    }
    #[cfg(target_os = "macos")]
    {
        let old = serde_json::json!({"Label": LABEL,"ProgramArguments":["/usr/bin/python3",current.join("strata.py"),"maintain"],
            "EnvironmentVariables":{"STRATA_HOME":s.state,"PATH":"/bin:/usr/bin"},"StartInterval":900,"RunAtLoad":true,"ProcessType":"Background","Nice":15});
        write(&s.service(), serde_json::to_vec(&old).unwrap());
        success(
            s.command("/usr/bin/plutil")
                .args(["-convert", "xml1", "--"])
                .arg(s.service())
                .output()
                .unwrap(),
        );
        write(
            &s.home.join("loaded"),
            format!(" path = {}\n", s.service().display()),
        );
    }
    let stop = if cfg!(target_os = "macos") {
        "bootout"
    } else {
        "stop"
    };
    assert!(!s
        .cli("install")
        .env("FAIL_CMD", stop)
        .output()
        .unwrap()
        .status
        .success());
    assert_eq!(fs::read_link(&current).unwrap(), release);
    let old_cmd = fs::symlink_metadata(&cmd).unwrap().ino();
    let old_git = fs::symlink_metadata(&adapter).unwrap().ino();
    let mut child = s.cli("install").spawn().unwrap();
    loop {
        for path in [&cmd, &adapter] {
            let report = |operation: &str, err: std::io::Error| -> ! {
                panic!(
                    "{operation} {} during upgrade failed: {err} (errno {:?}); link={:?}, current={:?}",
                    path.display(),
                    err.raw_os_error(),
                    fs::read_link(path),
                    fs::read_link(&current)
                )
            };
            assert!(fs::metadata(path)
                .unwrap_or_else(|err| report("stat", err))
                .is_file());
            let mut file = fs::File::open(path).unwrap_or_else(|err| report("open", err));
            file.read_exact(&mut [0])
                .unwrap_or_else(|err| report("read", err));
        }
        if let Some(status) = child.try_wait().unwrap() {
            assert!(status.success());
            break;
        }
        std::thread::yield_now();
    }
    let new_release = fs::read_link(&current).unwrap();
    assert_ne!(new_release, release);
    let executable = fs::metadata(new_release.join("strata-worktrees")).unwrap();
    for name in ["git", "strata.py"] {
        let alias = fs::symlink_metadata(new_release.join(name)).unwrap();
        assert_eq!(
            (alias.dev(), alias.ino()),
            (executable.dev(), executable.ino())
        );
    }
    let anton = s.home.join(".local/bin/anton-worktrees");
    let version = success(s.command(&anton).arg("--version").output().unwrap());
    assert!(version.stdout.starts_with(b"strata-worktrees "));
    assert_eq!(fs::read(release.join("git")).unwrap(), b"previous release");
    assert_eq!(fs::symlink_metadata(&cmd).unwrap().ino(), old_cmd);
    assert_eq!(fs::symlink_metadata(&adapter).unwrap().ino(), old_git);
    let version = success(s.command(&cmd).arg("--version").output().unwrap());
    assert!(version.stdout.starts_with(b"strata-worktrees "));
    let git_version = success(s.command(&adapter).arg("--version").output().unwrap());
    assert!(git_version.stdout.starts_with(b"git version "));
    s.run("install");
    assert_eq!(fs::read_link(current).unwrap(), new_release);
    write(&s.state.join("repositories.json"), b"{}");
    s.run("uninstall");
    assert!(!cmd.is_symlink() && !adapter.is_symlink() && !anton.is_symlink());
    assert_eq!(fs::read(s.state.join("repositories.json")).unwrap(), b"{}");
}

#[test]
fn standalone_warm_uses_the_same_git_as_the_installed_adapter() {
    let tmp = std::env::var_os("READY_TEST_TMP")
        .map_or_else(tempfile::tempdir, tempfile::tempdir_in)
        .unwrap();
    let s = Sandbox::with_temp(tmp);
    s.run("install");
    let shim = s.state.join("bin/git");
    let search = std::env::join_paths([
        shim.parent().unwrap(),
        Path::new("/opt/homebrew/bin"),
        Path::new("/usr/local/bin"),
        Path::new("/usr/bin"),
        Path::new("/bin"),
    ])
    .unwrap();
    let trace = s.home.join("seed-hits");
    let command = |program: &Path| {
        let mut cmd = s.command(program);
        cmd.env("PATH", &search)
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("STRATA_TRACE", &trace);
        cmd
    };
    let repo = s.home.join("project");
    let checkout = s.home.join("linked");
    let standalone = Path::new(CLI);
    let run = |c: &mut Command| success(c.output().unwrap());
    run(command(&shim).args(["init", "-q"]).arg(&repo));
    write(&repo.join("file"), b"shared data");
    let git = || {
        let mut cmd = command(&shim);
        cmd.arg("-C").arg(&repo);
        cmd
    };
    run(git().args(["add", "file"]));
    run(git().args([
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "fixture",
    ]));
    run(command(standalone).arg("register").arg(&repo));
    let warm = run(command(standalone).arg("warm"));
    if !String::from_utf8_lossy(&warm.stdout)
        .lines()
        .any(|line| line == r#"{"warm":true}"#)
    {
        assert!(
            std::env::var_os("STRATA_REQUIRE_NATIVE").is_none(),
            "native seed unavailable"
        );
        return;
    }
    run(git()
        .args(["worktree", "add", "--detach", "--"])
        .arg(&checkout)
        .arg("HEAD"));
    run(command(&s.user_cmd()).arg("clear-seeds"));
    assert_eq!(fs::read(checkout.join("file")).unwrap(), b"shared data");
    assert_eq!(fs::read_to_string(trace).unwrap_or_default(), "seed-hit\n");
}

#[cfg(target_os = "macos")]
#[test]
fn installed_git_gives_all_checkout_entries_fresh_apfs_times() {
    use std::os::macos::fs::MetadataExt as MacMetadataExt;
    use std::time::{Duration, SystemTime};

    let s = Sandbox::new();
    s.run("install");
    let repo = s.home.join("repo");
    let target = s.home.join("checkout");
    let outside = s.home.join("outside");
    write(&outside, b"keep this inode");
    let held = fs::File::open(&outside).unwrap();
    let shim = s.state.join("bin/git");
    // Use the same native Git search order as the public CLI qualification.
    // Older Apple Git cannot report its system and global attribute paths.
    let path = std::env::join_paths([
        s.stubs.as_path(),
        Path::new("/opt/homebrew/bin"),
        Path::new("/usr/local/bin"),
        Path::new("/usr/bin"),
        Path::new("/bin"),
    ])
    .unwrap();
    let command = |exe: &Path| {
        let mut cmd = s.command(exe);
        cmd.env("PATH", &path)
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .env("STRATA_TRACE", s.home.join("hits"));
        cmd
    };
    let run = |cmd: &mut Command| success(cmd.output().unwrap());
    let git = |dir: &Path| {
        let mut cmd = command(&shim);
        cmd.arg("-C").arg(dir);
        cmd
    };
    run(git(&s.home).args(["init", "-qb", "main"]).arg(&repo));
    write(&repo.join("nested/deep/file"), b"regular");
    write(&repo.join("executable"), b"#!/bin/sh\n");
    fs::set_permissions(repo.join("executable"), fs::Permissions::from_mode(0o755)).unwrap();
    symlink(&outside, repo.join("link")).unwrap();
    run(git(&repo).args(["add", "."]));
    run(git(&repo).args([
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "fixture",
    ]));
    let installed = s.user_cmd();
    run(command(&installed).arg("register").arg(&repo));
    let warm = run(command(&installed).arg("warm"));
    if !String::from_utf8(warm.stdout)
        .unwrap()
        .lines()
        .any(|s| s == r#"{"warm":true}"#)
    {
        assert!(
            std::env::var_os("STRATA_REQUIRE_NATIVE").is_none(),
            "APFS seed unavailable"
        );
        return;
    }

    let found = run(s
        .command("/usr/bin/find")
        .arg(s.state.join("seeds"))
        .args(["-type", "d", "-name", "tree"]));
    let seed = PathBuf::from(String::from_utf8(found.stdout).unwrap().trim_end());
    let paths = [
        ".",
        "nested",
        "nested/deep",
        "nested/deep/file",
        "executable",
        "link",
    ];
    let metadata = |root: &Path| paths.map(|name| fs::symlink_metadata(root.join(name)).unwrap());
    let times = |m: &fs::Metadata| {
        [
            m.created().unwrap(),
            m.modified().unwrap(),
            m.accessed().unwrap(),
        ]
    };
    let snapshot = |m: &fs::Metadata| {
        (
            times(m),
            m.ino(),
            m.mode(),
            m.st_flags(),
            m.ctime(),
            m.ctime_nsec(),
        )
    };
    let source_before = metadata(&repo).each_ref().map(snapshot);
    let seed_before = metadata(&seed).each_ref().map(snapshot);
    let outside_before = snapshot(&held.metadata().unwrap());
    std::thread::sleep(Duration::from_millis(100));
    let start = SystemTime::now();
    run(git(&repo)
        .args(["worktree", "add", "--detach"])
        .arg(&target)
        .arg("HEAD"));
    let end = SystemTime::now();
    let created = metadata(&target);
    let seed_after = metadata(&seed).each_ref().map(snapshot);
    run(command(&installed).arg("clear-seeds"));

    assert_eq!(fs::read(s.home.join("hits")).unwrap(), b"seed-hit\n");
    assert_eq!(seed_before, seed_after);
    assert_eq!(source_before, metadata(&repo).each_ref().map(snapshot));
    assert_eq!(outside_before, snapshot(&held.metadata().unwrap()));
    assert_eq!(outside_before, snapshot(&fs::metadata(&outside).unwrap()));
    assert_eq!(fs::read_link(target.join("link")).unwrap(), outside);
    assert_eq!(
        fs::read(target.join("nested/deep/file")).unwrap(),
        b"regular"
    );
    assert_eq!(
        fs::metadata(target.join("executable")).unwrap().mode() & 0o111,
        0o111
    );
    assert!(seed_before.iter().all(|(times, ..)| times[0] < start));
    for (name, m) in paths.iter().zip(&created) {
        for (label, value) in ["birth", "mtime", "atime"].into_iter().zip(times(m)) {
            assert!(
                (start..=end).contains(&value),
                "{name} {label} {value:?} outside checkout window {start:?}..={end:?}"
            );
        }
    }
    assert!(run(git(&target).args(["status", "--porcelain"]))
        .stdout
        .is_empty());
}
