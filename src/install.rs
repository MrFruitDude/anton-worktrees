use anyhow::{bail, ensure, Context, Result};
use fs2::FileExt;
use sha2::{Digest, Sha256};
use std::env;
use std::ffi::OsStr;
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{ErrorKind, Read, Seek, SeekFrom, Write};
use std::os::unix::fs::{symlink, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::Command;

const UNIT: &str = "strata-worktrees";
const BEGIN: &str = "# strata-worktrees user PATH";
const END: &str = "# end strata-worktrees";

fn metadata(path: &Path) -> Result<Option<Metadata>> {
    match fs::symlink_metadata(path) {
        Ok(m) => Ok(Some(m)),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e).with_context(|| path.display().to_string()),
    }
}

fn utf8(path: &Path) -> Result<&str> {
    path.to_str().context("installation paths must be UTF-8")
}

fn atomic(path: &Path, bytes: &[u8]) -> Result<()> {
    let parent = path.parent().context("missing parent")?;
    fs::create_dir_all(parent)?;
    let mut tmp = tempfile::NamedTempFile::new_in(parent)?;
    tmp.write_all(bytes)?;
    tmp.as_file().sync_all()?;
    tmp.persist(path)?;
    Ok(())
}

fn native_path(state: &Path) -> Result<String> {
    let skip: Vec<_> = [env::current_exe()?, state.join("bin/git")]
        .iter()
        .filter_map(|p| fs::metadata(p).ok())
        .map(|m| (m.dev(), m.ino()))
        .collect();
    let path = env::var_os("PATH").context("native Git missing from PATH")?;
    for dir in env::split_paths(&path) {
        let dir = env::current_dir()?.join(dir);
        let git = dir.join("git");
        if let Ok(m) = fs::metadata(&git) {
            let name = std::ffi::CString::new(git.as_os_str().as_encoded_bytes())?;
            if m.is_file()
                && unsafe { libc::access(name.as_ptr(), libc::X_OK) } == 0
                && !skip.contains(&(m.dev(), m.ino()))
            {
                let mut dirs = vec![dir];
                for d in ["/usr/bin", "/bin", "/usr/sbin", "/sbin"].map(PathBuf::from) {
                    if !dirs.contains(&d) {
                        dirs.push(d);
                    }
                }
                return env::join_paths(dirs)?
                    .into_string()
                    .map_err(|_| anyhow::anyhow!("Git PATH must be UTF-8"));
            }
        }
    }
    bail!("native Git missing from PATH")
}

fn checked(command: &mut Command) -> Result<()> {
    let status = command
        .status()
        .with_context(|| format!("run {command:?}"))?;
    ensure!(status.success(), "{command:?} failed ({status})");
    Ok(())
}

#[cfg(not(target_os = "macos"))]
mod scheduler {
    use super::*;
    use std::os::unix::fs::FileTypeExt;

    const MARKER: &str = "# Managed by strata-worktrees";
    const TIMER: &str = "[Unit]\nDescription=Periodic Git worktree maintenance\n[Timer]\nOnStartupSec=1min\nOnUnitInactiveSec=15min\n[Install]\nWantedBy=timers.target\n";
    const SERVICE: &str =
        "[Unit]\nDescription=Strata Git worktree maintenance\n[Service]\nType=oneshot\n";
    const TUNING: &str = "Nice=15\nIOSchedulingClass=idle\n";

    fn escape(s: &str) -> String {
        let mut value = String::new();
        for c in s.chars() {
            match c {
                '%' => value.push_str("%%"),
                '"' => value.push_str("\\\""),
                '\\' => value.push_str("\\\\"),
                c if c.is_ascii_control() => value.push_str(&format!("\\x{:02x}", c as u8)),
                c => value.push(c),
            }
        }
        value
    }

    fn quote(s: &str) -> String {
        format!("\"{}\"", escape(s))
    }

    fn ctl() -> Command {
        let mut c = Command::new("systemctl");
        c.arg("--user");
        let runtime = PathBuf::from(format!("/run/user/{}", unsafe { libc::getuid() }));
        if env::var_os("XDG_RUNTIME_DIR").is_none()
            && fs::metadata(runtime.join("bus")).is_ok_and(|m| m.file_type().is_socket())
        {
            c.env("XDG_RUNTIME_DIR", runtime);
        }
        c
    }

    // A unit from a higher-priority directory or an already loaded transient
    // unit can have the same name even when the user file is absent.
    fn check_fragment(path: &Path, exists: bool) -> Result<()> {
        let out = ctl()
            .args(["show", "--all", "-p", "LoadState", "-p", "FragmentPath"])
            .arg(path.file_name().unwrap())
            .output()?;
        let text = std::str::from_utf8(&out.stdout)?;
        let property = |name: &str| text.lines().find_map(|line| line.strip_prefix(name));
        if property("LoadState=") == Some("not-found")
            && property("FragmentPath=") == Some("")
            && (out.status.success() || out.status.code() == Some(4))
        {
            return Ok(());
        }
        ensure!(
            out.status.success() && exists && property("FragmentPath=") == path.to_str(),
            "cannot verify loaded unit {}: {} {}",
            path.display(),
            text.trim(),
            String::from_utf8_lossy(&out.stderr).trim()
        );
        Ok(())
    }

    // Accept only the reference installer layout and the earlier Rust layout.
    fn legacy_unit(text: &str, state: &str) -> bool {
        let Some(fields) = text
            .strip_prefix(&format!("{MARKER}\n{SERVICE}"))
            .and_then(|s| s.strip_suffix(TUNING))
        else {
            return false;
        };
        let mut lines = fields.lines();
        let Some(exec) = lines.next().and_then(|l| l.strip_prefix("ExecStart=")) else {
            return false;
        };
        let Some(vars) = lines.next().and_then(|l| l.strip_prefix("Environment=")) else {
            return false;
        };
        let legacy_quote = |s: &str| quote(s).replace('$', "$$");
        if exec.starts_with("\"/")
            && exec.ends_with(&format!(
                " {} maintain",
                legacy_quote(&format!("{state}/current/strata.py"))
            ))
        {
            return vars.starts_with(&format!(
                "{} \"PATH=",
                legacy_quote(&format!("STRATA_HOME={state}"))
            )) && vars.ends_with('"')
                && lines.next().is_none();
        }
        exec.starts_with('/')
            && exec.ends_with(&format!(" {state}/current/strata-worktrees maintain"))
            && vars == format!("STRATA_HOME={state}")
            && lines
                .next()
                .is_some_and(|l| l.starts_with("Environment=PATH="))
            && lines.next().is_none()
    }

    pub struct Service {
        unit: PathBuf,
        timer: PathBuf,
        body: String,
        schedule: String,
        old_unit: Option<String>,
        old_timer: Option<String>,
        legacy: bool,
    }
    impl Service {
        pub fn inspect(home: &Path, state: &Path, enable: bool) -> Result<Self> {
            let dir = home.join(".config/systemd/user");
            let unit = dir.join(format!("{UNIT}.service"));
            let timer = dir.join(format!("{UNIT}.timer"));
            let exe = state.join("current/strata-worktrees");
            let path = if enable {
                native_path(state)?
            } else {
                String::new()
            };
            let state = utf8(state)?;
            let owner = format!(
                "{MARKER}\n# State SHA-256: {:x}\n",
                Sha256::digest(state.as_bytes())
            );
            // systemd rejects quotes, backslashes and controls in argv[0].
            // For those paths a fixed shell command execs the positional
            // arguments verbatim. ':' disables systemd dollar expansion.
            let exe = utf8(&exe)?;
            let exec = if exe
                .chars()
                .any(|c| c.is_control() || matches!(c, '\'' | '"' | '\\'))
            {
                format!(":/bin/sh -c 'exec \"$@\"' sh {} maintain", quote(exe))
            } else {
                format!("{} maintain", quote(&format!(":{exe}")))
            };
            let prefix = |option: &str| {
                format!(
                    "{owner}{SERVICE}ExecStart={exec}{option}\nEnvironment={} \"PATH=",
                    quote(&format!("STRATA_HOME={state}"))
                )
            };
            let old_prefix = prefix("");
            let backlog_prefix = prefix(" --backlog");
            let suffix = format!("\"\n{TUNING}");
            let body = format!("{backlog_prefix}{}{suffix}", escape(&path));
            let schedule = format!("{owner}{TIMER}");
            let file = |p: &Path| -> Result<Option<String>> {
                if let Some(m) = metadata(p)? {
                    ensure!(
                        m.is_file() && m.uid() == unsafe { libc::getuid() },
                        "service name collision: {}",
                        p.display()
                    );
                    return Ok(Some(fs::read_to_string(p)?));
                }
                Ok(None)
            };
            let old = file(&unit)?;
            let old_timer = file(&timer)?;
            let legacy = old.as_ref().is_some_and(|text| legacy_unit(text, state));
            if let Some(text) = &old {
                ensure!(
                    text.strip_prefix(&backlog_prefix)
                        .or_else(|| text.strip_prefix(&old_prefix))
                        .and_then(|t| t.strip_suffix(&suffix))
                        .is_some_and(|path| !path.contains('\n'))
                        || legacy,
                    "service name collision: {}",
                    unit.display()
                );
            }
            if let Some(text) = &old_timer {
                ensure!(
                    *text == schedule || (old.is_some() && *text == format!("{MARKER}\n{TIMER}")),
                    "timer name collision: {}",
                    timer.display()
                );
            }
            let (has_unit, has_timer) = (old.is_some(), old_timer.is_some());
            if enable || has_unit || has_timer {
                check_fragment(&unit, has_unit)?;
                check_fragment(&timer, has_timer)?;
            }
            Ok(Self {
                unit,
                timer,
                body,
                schedule,
                old_unit: old,
                old_timer,
                legacy,
            })
        }

        pub fn before_switch(&mut self) -> Result<()> {
            if self.legacy {
                // The old service may run Python on current/strata.py. Stop
                // its timer and process before this name becomes a native ELF.
                if self.old_timer.is_some() {
                    checked(ctl().args(["stop", "strata-worktrees.timer"]))?;
                }
                checked(ctl().args(["stop", "strata-worktrees.service"]))?;
            }
            Ok(())
        }

        pub fn apply(&self, enable: bool) -> Result<()> {
            if enable {
                atomic(&self.unit, self.body.as_bytes())?;
                atomic(&self.timer, self.schedule.as_bytes())?;
                checked(ctl().arg("daemon-reload"))?;
                checked(ctl().args(["enable", "--now", "strata-worktrees.timer"]))?;
                checked(ctl().args(["start", "strata-worktrees.service"]))?;
            } else if self.old_timer.is_some() || self.old_unit.is_some() {
                if self.old_timer.is_some() {
                    checked(ctl().args(["disable", "--now", "strata-worktrees.timer"]))?;
                }
                if self.old_unit.is_some() {
                    checked(ctl().args(["stop", "strata-worktrees.service"]))?;
                }
                let files = [(&self.timer, &self.old_timer), (&self.unit, &self.old_unit)];
                let remove = || -> Result<()> {
                    for (path, old) in files {
                        if old.is_some() {
                            fs::remove_file(path)?;
                        }
                    }
                    checked(ctl().arg("daemon-reload"))
                };
                if let Err(e) = remove() {
                    // Keep the ownership evidence for a retry if systemd
                    // still has the old fragment in its cache.
                    for (path, old) in files {
                        if let Some(text) = old {
                            if metadata(path)?.is_none() {
                                atomic(path, text.as_bytes())?;
                            }
                        }
                    }
                    return Err(e);
                }
            }
            Ok(())
        }
    }
}

#[cfg(any(target_os = "macos", test))]
mod launch_agent {
    use super::*;
    pub const LABEL: &str = "io.github.strata-worktrees.maintenance";
    fn xml(value: &str) -> Result<String> {
        ensure!(
            value.chars().all(|c| matches!(c, '\t' | '\r' | '\n')
                || (c >= ' ' && c != '\u{fffe}' && c != '\u{ffff}')),
            "path contains an invalid XML character"
        );
        Ok(value
            .replace('&', "&amp;")
            .replace('<', "&lt;")
            .replace('>', "&gt;")
            .replace('\r', "&#13;"))
    }
    pub fn plist(state: &Path, path: &str) -> Result<String> {
        let exe = xml(utf8(&state.join("current/strata-worktrees"))?)?;
        let state = xml(utf8(state)?)?;
        let path = xml(path)?;
        Ok(format!("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<plist version=\"1.0\"><dict><key>Label</key><string>{LABEL}</string><key>ProgramArguments</key><array><string>{exe}</string><string>maintain</string></array><key>EnvironmentVariables</key><dict><key>STRATA_HOME</key><string>{state}</string><key>PATH</key><string>{path}</string></dict><key>StartInterval</key><integer>900</integer><key>RunAtLoad</key><true/><key>ProcessType</key><string>Background</string><key>Nice</key><integer>15</integer></dict></plist>\n"))
    }

    #[test]
    fn plist_preserves_literal_xml_text() {
        let s = plist(Path::new("/tmp/a&<'\"/\r"), "/git<&>/bin").unwrap();
        assert!(s.contains("<string>/tmp/a&amp;&lt;'\"/&#13;/current/strata-worktrees</string><string>maintain</string>"));
        assert!(s.contains("<string>/git&lt;&amp;&gt;/bin</string>"));
        assert!(s.contains(LABEL));
        assert!(plist(Path::new("/a\x01"), "/bin").is_err());
    }
}

#[cfg(target_os = "macos")]
mod scheduler {
    use super::launch_agent::{plist, LABEL};
    use super::*;
    use serde_json::{json, Value};
    pub struct Service {
        path: PathBuf,
        body: String,
        domain: String,
        loaded: bool,
        same: bool,
        exists: bool,
    }
    impl Service {
        pub fn inspect(home: &Path, state: &Path, enable: bool) -> Result<Self> {
            let path = home
                .join("Library/LaunchAgents")
                .join(format!("{LABEL}.plist"));
            let body = if enable {
                plist(state, &native_path(state)?)?
            } else {
                String::new()
            };
            let exists = metadata(&path)?;
            let mut same = false;
            if let Some(m) = &exists {
                ensure!(
                    m.is_file() && m.uid() == unsafe { libc::getuid() },
                    "service name collision: {}",
                    path.display()
                );
                let out = Command::new("/usr/bin/plutil")
                    .args(["-convert", "json", "-o", "-", "--"])
                    .arg(&path)
                    .output()?;
                ensure!(out.status.success(), "cannot read {}", path.display());
                let saved: Value = serde_json::from_slice(&out.stdout)?;
                let args = &saved["ProgramArguments"];
                let current = state.join("current/strata-worktrees");
                let legacy = state.join("current/strata.py");
                let valid_args = *args == json!([utf8(&current)?, "maintain"])
                    || (args[0].as_str().is_some_and(|s| Path::new(s).is_absolute())
                        && *args == json!([args[0], utf8(&legacy)?, "maintain"]));
                let saved_path = &saved["EnvironmentVariables"]["PATH"];
                ensure!(
                    valid_args
                        && saved_path.is_string()
                        && saved
                            == json!({
                                "Label": LABEL, "ProgramArguments": args, "StartInterval": 900, "RunAtLoad": true,
                                "ProcessType": "Background", "Nice": 15,
                                "EnvironmentVariables": {"STRATA_HOME": utf8(state)?, "PATH": saved_path}
                            }),
                    "service name collision: {}",
                    path.display()
                );
                same = fs::read(&path)? == body.as_bytes();
            }
            let domain = format!("gui/{}", unsafe { libc::getuid() });
            let mut loaded = false;
            if enable || exists.is_some() {
                let out = Command::new("launchctl")
                    .args(["print", &format!("{domain}/{LABEL}")])
                    .output()?;
                loaded = out.status.success();
                if loaded {
                    let text = std::str::from_utf8(&out.stdout)?;
                    ensure!(
                        exists.is_some()
                            && text
                                .lines()
                                .find_map(|line| line.trim_start().strip_prefix("path = "))
                                == path.to_str(),
                        "loaded LaunchAgent name collision: {LABEL}"
                    );
                } else {
                    // launchctl print identifies a missing service with ESRCH or
                    // launchd's "could not find service" diagnostic.
                    ensure!(
                        matches!(out.status.code(), Some(3 | 113))
                            || String::from_utf8_lossy(&out.stderr)
                                .to_ascii_lowercase()
                                .contains("could not find service"),
                        "launchctl print failed: {}",
                        String::from_utf8_lossy(&out.stderr)
                    );
                }
            }
            Ok(Self {
                path,
                body,
                domain,
                loaded,
                same,
                exists: exists.is_some(),
            })
        }
        pub fn before_switch(&mut self) -> Result<()> {
            if self.loaded && !self.same {
                self.bootout()?;
                self.loaded = false;
            }
            Ok(())
        }
        fn bootout(&self) -> Result<()> {
            checked(
                Command::new("launchctl").args(["bootout", &format!("{}/{LABEL}", self.domain)]),
            )
        }
        pub fn apply(&self, enable: bool) -> Result<()> {
            if !enable && self.loaded {
                self.bootout()?;
            }
            if enable {
                if !self.same {
                    atomic(&self.path, self.body.as_bytes())?;
                }
                if !self.loaded || !self.same {
                    checked(
                        Command::new("launchctl")
                            .args(["bootstrap", &self.domain])
                            .arg(&self.path),
                    )?;
                }
            } else if self.exists {
                fs::remove_file(&self.path)?;
            }
            Ok(())
        }
    }
}

fn shell_block(state: &Path, enable: bool) -> Result<String> {
    let dir = state.join("bin");
    let raw = utf8(&dir)?;
    ensure!(
        !enable || !raw.contains(':'),
        "PATH entries cannot contain ':'"
    );
    let prefix = if raw
        .bytes()
        .all(|c| c.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&c))
    {
        raw.to_owned()
    } else {
        format!("'{}'", raw.replace('\'', "'\"'\"'"))
    };
    Ok(format!("\n{BEGIN}\ncase \":$PATH:\" in \":\"{prefix}\":\"*) ;; *) export PATH={prefix}:\"$PATH\" ;; esac\n{END}\n"))
}

struct Profile {
    path: PathBuf,
    file: Option<File>,
    old: Vec<u8>,
    block: Vec<u8>,
    offset: Option<usize>,
}

fn contains(haystack: &[u8], needle: &[u8]) -> bool {
    haystack.windows(needle.len()).any(|s| s == needle)
}

impl Profile {
    fn inspect(path: PathBuf, block: &[u8], enable: bool) -> Result<Option<Self>> {
        let mut old = Vec::new();
        let file = if let Some(m) = metadata(&path)? {
            if !enable {
                // Read-only files and symlinks to unmodified dotfiles need no edit.
                let input = OpenOptions::new()
                    .read(true)
                    .custom_flags(libc::O_NONBLOCK)
                    .open(&path);
                match input {
                    Ok(mut f) if f.metadata()?.is_file() => {
                        f.read_to_end(&mut old)?;
                    }
                    Err(e) if e.kind() != ErrorKind::NotFound => return Err(e.into()),
                    _ => {}
                }
                if !contains(&old, BEGIN.as_bytes()) && !contains(&old, END.as_bytes()) {
                    return Ok(None);
                }
                old.clear();
            }
            ensure!(
                m.is_file() && m.uid() == unsafe { libc::getuid() },
                "configure PATH manually in {}",
                path.display()
            );
            let mut f = OpenOptions::new()
                .read(true)
                .write(true)
                .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
                .open(&path)?;
            let m = f.metadata()?;
            ensure!(
                m.is_file() && m.uid() == unsafe { libc::getuid() },
                "unsafe profile {}",
                path.display()
            );
            f.lock_exclusive()?;
            f.read_to_end(&mut old)?;
            Some(f)
        } else if enable {
            None
        } else {
            return Ok(None);
        };
        let offset = old.windows(block.len()).position(|chunk| chunk == block);
        // Validate all markers, including duplicates or an orphaned end marker.
        let outside = match offset {
            Some(i) => [&old[..i], &old[i + block.len()..]],
            None => [&old[..], &[][..]],
        };
        ensure!(
            outside
                .iter()
                .all(|s| !contains(s, BEGIN.as_bytes()) && !contains(s, END.as_bytes())),
            "custom strata-worktrees PATH block in {}",
            path.display()
        );
        if offset.is_some() == enable {
            return Ok(None);
        }
        Ok(Some(Self {
            path,
            file,
            old,
            block: block.to_vec(),
            offset,
        }))
    }

    fn apply(self) -> Result<()> {
        let mut f = match self.file {
            Some(f) => f,
            None => {
                let f = OpenOptions::new()
                    .write(true)
                    .create_new(true)
                    .mode(0o600)
                    .open(self.path)?;
                f.lock_exclusive()?;
                f
            }
        };
        if let Some(i) = self.offset {
            f.seek(SeekFrom::Start(i as u64))?;
            f.write_all(&self.old[i + self.block.len()..])?;
            f.set_len((self.old.len() - self.block.len()) as u64)?;
        } else {
            f.write_all(&self.block)?;
        }
        f.sync_all()?;
        Ok(())
    }
}

fn profiles(home: &Path, state: &Path, enable: bool) -> Result<Vec<Profile>> {
    let shell = env::var_os("SHELL").unwrap_or_else(|| "/bin/bash".into());
    let files = match Path::new(&shell).file_name().and_then(OsStr::to_str) {
        Some("zsh") => {
            let dir = env::var_os("ZDOTDIR")
                .map(PathBuf::from)
                .unwrap_or_else(|| home.to_owned());
            [dir.join(".zprofile"), dir.join(".zshrc")]
        }
        Some("bash") => {
            let mut login = home.join(".profile");
            for name in [".bash_profile", ".bash_login"] {
                let candidate = home.join(name);
                if metadata(&candidate)?.is_some() {
                    login = candidate;
                    break;
                }
            }
            [login, home.join(".bashrc")]
        }
        _ if !enable => return Ok(vec![]),
        _ => bail!("add {} to PATH manually", state.join("bin").display()),
    };
    // Avoid taking a second exclusive lock on the same hard-linked profile.
    let mut seen = Vec::new();
    let mut plans = Vec::new();
    let block = shell_block(state, enable)?;
    for path in files {
        if let Some(m) = metadata(&path)? {
            if m.is_file() {
                if seen.contains(&(m.dev(), m.ino())) {
                    continue;
                }
                seen.push((m.dev(), m.ino()));
            }
        }
        if let Some(p) = Profile::inspect(path, block.as_bytes(), enable)? {
            plans.push(p);
        }
    }
    Ok(plans)
}

fn check_link(path: &Path, allowed: &[PathBuf]) -> Result<bool> {
    if metadata(path)?.is_none() {
        return Ok(false);
    }
    ensure!(
        fs::read_link(path).is_ok_and(|dest| allowed.contains(&dest)),
        "installation path collision: {}",
        path.display()
    );
    Ok(true)
}

fn check_directory(path: &Path) -> Result<()> {
    if let Some(m) = metadata(path)? {
        ensure!(
            m.is_dir() && m.uid() == unsafe { libc::getuid() },
            "installation directory collision: {}",
            path.display()
        );
    }
    Ok(())
}

fn check_current(state: &Path) -> Result<()> {
    let current = state.join("current");
    if metadata(&current)?.is_some() {
        let dest = state.join(fs::read_link(&current).context("current is not a release link")?);
        ensure!(
            dest.parent() == Some(state.join("versions").as_path())
                && dest
                    .file_name()
                    .and_then(OsStr::to_str)
                    .is_some_and(|s| s.len() == 16 && s.bytes().all(|b| b.is_ascii_hexdigit()))
                && metadata(&dest)?.is_some_and(|m| m.is_dir()),
            "current points outside the installed releases: {}",
            current.display()
        );
    }
    Ok(())
}

fn stage_release(state: &Path) -> Result<PathBuf> {
    let versions = state.join("versions");
    check_directory(&versions)?;
    fs::create_dir_all(&versions)?;
    check_current(state)?;
    let bytes = fs::read(env::current_exe()?)?;
    let digest = Sha256::digest(&bytes);
    let dest = versions.join(&format!("{digest:x}")[..16]);
    // Build the entire release (including aliases used by the Python layout)
    // before a single rename makes it visible to running clients.
    if metadata(&dest)?.is_none() {
        let stage = tempfile::tempdir_in(&versions)?;
        let target = stage.path().join(UNIT);
        let mut bin = File::create(&target)?;
        bin.write_all(&bytes)?;
        bin.set_permissions(fs::Permissions::from_mode(0o755))?;
        bin.sync_all()?;
        for name in ["git", "strata.py"] {
            fs::hard_link(&target, stage.path().join(name))?;
        }
        fs::rename(stage.path(), &dest)?;
    } else {
        check_directory(&dest)?;
        let target = dest.join(UNIT);
        ensure!(
            metadata(&target)?.is_some_and(|m| m.is_file() && m.mode() & 0o111 != 0)
                && fs::read(&target)? == bytes,
            "installed release differs: {}",
            target.display()
        );
        let executable = fs::metadata(&target)?;
        for name in ["git", "strata.py"] {
            let alias = dest.join(name);
            let entry = fs::symlink_metadata(&alias)?;
            let matches = if entry.is_symlink() {
                fs::read_link(&alias)? == Path::new(UNIT)
            } else {
                entry.dev() == executable.dev() && entry.ino() == executable.ino()
            };
            ensure!(matches, "release alias differs: {name}");
        }
    }
    Ok(dest)
}

fn switch_current(next: &Path, current: &Path) -> Result<()> {
    #[cfg(target_os = "macos")]
    if metadata(current)?.is_some() {
        use std::ffi::CString;
        use std::os::unix::ffi::OsStrExt;

        // Keep both symlinks linked throughout the switch on Darwin. The
        // staging directory now holds the previous link and cleans it up.
        let from = CString::new(next.as_os_str().as_bytes())?;
        let to = CString::new(current.as_os_str().as_bytes())?;
        if unsafe { libc::renamex_np(from.as_ptr(), to.as_ptr(), libc::RENAME_SWAP) } != 0 {
            return Err(std::io::Error::last_os_error())
                .with_context(|| format!("exchange release link {}", current.display()));
        }
        return Ok(());
    }

    fs::rename(next, current).with_context(|| format!("publish release link {}", current.display()))
}

pub fn manage(action: &str, state: &Path) -> Result<()> {
    let home = env::var_os("HOME")
        .map(PathBuf::from)
        .context("HOME is not set")?;
    ensure!(home.is_absolute(), "HOME must be absolute");
    // Different STRATA_HOME values still share command, service and profile names.
    let lock = File::open(&home)?;
    lock.lock_exclusive()?;
    let current = state.join("current");
    let command = home.join(".local/bin/strata-worktrees");
    let anton = home.join(".local/bin/anton-worktrees");
    let git = state.join("bin/git");
    let install = action == "install";
    match action {
        "enable-shell" | "disable-shell" => {
            let enable = action == "enable-shell";
            if enable {
                ensure!(
                    git.is_file() && check_link(&git, &[current.join("git"), current.join(UNIT)])?,
                    "install first"
                );
            }
            for p in profiles(&home, state, enable)? {
                p.apply()?;
            }
            return Ok(());
        }
        "install" | "uninstall" => {}
        _ => bail!("unknown install action {action}"),
    }
    check_directory(&state.join("bin"))?;
    let command_targets = [current.join("strata.py"), current.join(UNIT)];
    let git_targets = [current.join("git"), current.join(UNIT)];
    let has_command = check_link(&command, &command_targets)?;
    let has_anton = check_link(&anton, &[current.join(UNIT)])?;
    let has_git = check_link(&git, &git_targets)?;
    let mut service = scheduler::Service::inspect(&home, state, install)?;
    if install {
        fs::create_dir_all(command.parent().unwrap())?;
        fs::create_dir_all(git.parent().unwrap())?;
        let release = stage_release(state)?;
        let stage = tempfile::tempdir_in(state)?;
        let next = stage.path().join("current");
        symlink(release, &next)?;
        service.before_switch()?;
        switch_current(&next, &current)?;
        if !has_command {
            symlink(current.join(UNIT), &command)?;
        }
        if !has_anton {
            symlink(current.join(UNIT), &anton)?;
        }
        if !has_git {
            symlink(current.join("git"), &git)?;
        }
        service.apply(true)?;
        println!(
            "Installed {}. Run anton-worktrees enable-shell to configure PATH.",
            anton.display()
        );
    } else {
        let plans = profiles(&home, state, false)?;
        service.apply(false)?;
        for p in plans {
            p.apply()?;
        }
        if has_git && check_link(&git, &git_targets)? {
            fs::remove_file(git)?;
        }
        if has_anton && check_link(&anton, &[current.join(UNIT)])? {
            fs::remove_file(anton)?;
        }
        if has_command && check_link(&command, &command_targets)? {
            fs::remove_file(command)?;
        }
        println!(
            "Removed the user service and commands. Repository settings and caches were retained."
        );
    }
    Ok(())
}
