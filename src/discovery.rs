use anyhow::{Context, Result};
use serde_json::{json, Value};
use std::collections::HashSet;
use std::ffi::{CString, OsStr};
use std::fs::{self, File, OpenOptions};
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, RawFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const MAX_ENTRIES: usize = 128;
const ENTRIES_PER_ROOT_TURN: usize = 16;
const MAX_CANDIDATES: usize = 8;
const MAX_DEPTH: usize = 2;
const MAX_SECONDS: Duration = Duration::from_millis(500);
const RESCAN_SECONDS: u64 = 30;
const PAGE_BYTES: usize = 4096;
const META_LIMIT: usize = 4096;
const SKIP: &[&str] = &[
    "node_modules",
    "vendor",
    "target",
    "dist",
    "build",
    "__pycache__",
];
const O_PATH: i32 = 0x200000;
const RESOLVE_NO_XDEV: u64 = 1;
const RESOLVE_NO_SYMLINKS: u64 = 4;
const RESOLVE_BENEATH: u64 = 8;

#[cfg(target_os = "linux")]
#[repr(C)]
struct OpenHow {
    flags: u64,
    mode: u64,
    resolve: u64,
}

#[cfg(target_os = "linux")]
fn open_beneath(dir: RawFd, name: impl Into<Vec<u8>>, flags: i32) -> io::Result<File> {
    let name = CString::new(name).map_err(|_| io::Error::from_raw_os_error(libc::EINVAL))?;
    let how = OpenHow {
        flags: (flags | libc::O_CLOEXEC) as u64,
        mode: 0,
        resolve: RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_XDEV,
    };
    let fd = unsafe {
        libc::syscall(
            libc::SYS_openat2,
            dir,
            name.as_ptr(),
            &how,
            std::mem::size_of::<OpenHow>(),
        ) as i32
    };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { File::from_raw_fd(fd) })
}

#[cfg(target_os = "linux")]
fn child_dir(parent: RawFd, name: &[u8]) -> io::Result<File> {
    // Traversing the final dot still requires search permission on the child.
    let mut path = Vec::with_capacity(name.len() + 3);
    path.extend_from_slice(name);
    path.extend_from_slice(b"/.");
    let file = open_beneath(parent, path, libc::O_RDONLY | libc::O_DIRECTORY)?;
    let m = file.metadata()?;
    if m.uid() != unsafe { libc::getuid() } || m.mode() & 0o022 != 0 {
        return Err(io::Error::from_raw_os_error(libc::EACCES));
    }
    Ok(file)
}

fn open_anchor(path: &Path) -> Result<File> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC)
        .open(path)?;
    let meta = file.metadata()?;
    anyhow::ensure!(
        meta.uid() == unsafe { libc::getuid() } && meta.mode() & 0o022 == 0,
        "untrusted watch root"
    );
    Ok(file)
}

#[cfg(target_os = "linux")]
fn read_metadata(root: RawFd, name: &[u8]) -> Option<Vec<u8>> {
    let pinned = open_beneath(root, name, O_PATH).ok()?;
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    if unsafe { libc::fstat(pinned.as_raw_fd(), &mut st) } != 0 {
        return None;
    }
    if (st.st_mode & libc::S_IFMT) != libc::S_IFREG
        || st.st_uid != unsafe { libc::getuid() }
        || st.st_nlink != 1
        || st.st_size <= 0
        || st.st_size as usize > META_LIMIT
    {
        return None;
    }
    let proc_path = format!("/proc/self/fd/{}", pinned.as_raw_fd());
    let mut bytes = fs::read(proc_path).ok()?;
    if bytes.len() > META_LIMIT || bytes.contains(&0) {
        return None;
    }
    if bytes.last() == Some(&b'\n') {
        bytes.pop();
    }
    Some(bytes)
}

fn git_pointer(parent: &Path, bytes: &[u8]) -> Option<PathBuf> {
    if bytes.is_empty() || bytes.contains(&b'\n') || bytes.contains(&b'\r') {
        return None;
    }
    let raw = PathBuf::from(OsStr::from_bytes(bytes));
    if raw.is_absolute() {
        return Some(raw);
    }
    let parts: Vec<_> = raw.components().collect();
    let mut result = parent.to_path_buf();
    let mut index = 0;
    while index < parts.len() && matches!(parts[index], std::path::Component::ParentDir) {
        result.pop();
        index += 1;
    }
    for part in &parts[index..] {
        match part {
            std::path::Component::CurDir => {}
            std::path::Component::Normal(v) => result.push(v),
            _ => return None,
        }
    }
    Some(result)
}

fn proc_path(fd: RawFd) -> PathBuf {
    PathBuf::from(format!("/proc/self/fd/{fd}"))
}

#[cfg(target_os = "linux")]
fn verify_candidate(
    git: &Path,
    path: &Path,
    dir: RawFd,
    roots: &[PathBuf],
    known: &HashSet<PathBuf>,
    deadline: Instant,
) -> Result<Option<PathBuf>> {
    let Some(marker) = read_metadata(dir, b".git") else {
        return Ok(None);
    };
    let Some(target) = marker.strip_prefix(b"gitdir: ") else {
        return Ok(None);
    };
    let Some(admin) = git_pointer(path, target) else {
        return Ok(None);
    };
    if admin.parent().and_then(Path::file_name) != Some(OsStr::new("worktrees")) {
        return Ok(None);
    }
    let Some(common) = admin.parent().and_then(Path::parent).map(Path::to_path_buf) else {
        return Ok(None);
    };
    if known.contains(&common) {
        return Ok(None);
    }
    let Some(root) = roots.iter().find(|r| common.starts_with(r)) else {
        return Ok(None);
    };
    let anchor = open_anchor(root)?;
    if !crate::linux_worker::is_btrfs(&anchor)? {
        return Ok(None);
    }
    let rel = admin.strip_prefix(root).ok().unwrap_or(Path::new(""));
    let mut admin_fd = anchor;
    for comp in rel.components() {
        if let std::path::Component::Normal(s) = comp {
            admin_fd = child_dir(admin_fd.as_raw_fd(), s.as_bytes())?;
        } else {
            return Ok(None);
        }
    }
    let gd = read_metadata(admin_fd.as_raw_fd(), b"gitdir");
    let cd = read_metadata(admin_fd.as_raw_fd(), b"commondir");
    if gd
        .as_deref()
        .and_then(|v| git_pointer(&admin, v))
        .as_deref()
        != Some(&path.join(".git"))
    {
        return Ok(None);
    }
    if cd
        .as_deref()
        .and_then(|v| git_pointer(&admin, v))
        .as_deref()
        != Some(&common)
    {
        return Ok(None);
    }
    if Instant::now() >= deadline {
        return Ok(None);
    }

    let mut command = Command::new(git);
    command
        .args([
            "rev-parse",
            "--path-format=absolute",
            "--show-toplevel",
            "--git-dir",
            "--git-common-dir",
        ])
        .current_dir(proc_path(dir))
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .env_remove("GIT_DIR")
        .env_remove("GIT_WORK_TREE")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .env("GIT_OPTIONAL_LOCKS", "0")
        .env("GIT_TERMINAL_PROMPT", "0")
        .env("GIT_NO_LAZY_FETCH", "1");
    let timeout = deadline
        .saturating_duration_since(Instant::now())
        .min(Duration::from_millis(250));
    let child = command.spawn()?;
    let output = wait_timeout(child, timeout)?;
    if !output.status.success() {
        return Ok(None);
    }
    let expected = format!(
        "{}\n{}\n{}\n",
        path.display(),
        admin.display(),
        common.display()
    );
    if output.stdout == expected.as_bytes() {
        Ok(Some(common))
    } else {
        Ok(None)
    }
}

#[cfg(target_os = "linux")]
fn wait_timeout(mut child: std::process::Child, timeout: Duration) -> Result<std::process::Output> {
    let started = Instant::now();
    loop {
        if let Some(status) = child.try_wait()? {
            let mut stdout = Vec::new();
            if let Some(mut pipe) = child.stdout.take() {
                use std::io::Read;
                pipe.read_to_end(&mut stdout)?;
            }
            return Ok(std::process::Output {
                status,
                stdout,
                stderr: Vec::new(),
            });
        }
        if started.elapsed() >= timeout {
            child.kill()?;
            let _ = child.wait();
            anyhow::bail!("git discovery probe timed out");
        }
        std::thread::sleep(Duration::from_millis(2));
    }
}

fn leaf_marker_missing(parent: RawFd, child: &str) -> bool {
    let mut marker = Vec::with_capacity(child.len() + 5);
    marker.extend_from_slice(child.as_bytes());
    marker.extend_from_slice(b"/.git");
    matches!(
        open_beneath(parent, marker, O_PATH | libc::O_NOFOLLOW),
        Err(error) if error.raw_os_error() == Some(libc::ENOENT)
    )
}

// linux_dirent64 has d_off at byte 8, d_reclen at 16, d_type at 18
// and a variable-length name at 19. A Rust struct's tail padding is not
// part of that header, and the userspace buffer need not be aligned.
fn next_child(
    fd: RawFd,
    cookie: i64,
    budget: usize,
    at_leaf: bool,
    deadline: Instant,
) -> Result<(Option<String>, i64, usize, bool)> {
    if unsafe { libc::lseek(fd, cookie as libc::off_t, libc::SEEK_SET) } < 0 {
        return Err(io::Error::last_os_error().into());
    }
    let mut buf = [0u8; PAGE_BYTES];
    let len =
        unsafe { libc::syscall(libc::SYS_getdents64, fd, buf.as_mut_ptr(), buf.len()) as isize };
    if len < 0 {
        return Err(io::Error::last_os_error().into());
    }
    if len == 0 {
        return Ok((None, cookie, 1, true));
    }
    let mut offset = 0usize;
    let mut used = 0usize;
    let mut next = cookie;
    while offset < len as usize && used < budget {
        let remaining = &buf[offset..len as usize];
        anyhow::ensure!(remaining.len() >= 20, "truncated directory entry");
        let reclen = u16::from_ne_bytes(remaining[16..18].try_into()?) as usize;
        anyhow::ensure!(
            reclen >= 20 && reclen <= remaining.len(),
            "invalid directory entry"
        );
        next = i64::from_ne_bytes(remaining[8..16].try_into()?);
        let kind = remaining[18];
        let raw = &remaining[19..reclen];
        let end = raw
            .iter()
            .position(|b| *b == 0)
            .context("unterminated directory entry")?;
        used += 1;
        offset += reclen;
        let Ok(name) = std::str::from_utf8(&raw[..end]) else {
            continue;
        };
        if (kind == 0 || kind == libc::DT_DIR)
            && !name.is_empty()
            && !name.starts_with('.')
            && !SKIP.contains(&name)
        {
            // At maximum depth only the marker can make this directory relevant.
            // Charge its visit and reuse this directory page only for a definite
            // negative. Every other result gets the full path and Git checks.
            if at_leaf
                && used < budget
                && Instant::now() < deadline
                && leaf_marker_missing(fd, name)
            {
                used += 1;
                continue;
            }
            return Ok((Some(name.to_owned()), next, used, false));
        }
    }
    Ok((None, next, used, false))
}

fn now_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

pub fn discover(
    git: &Path,
    roots: &[PathBuf],
    known: &HashSet<PathBuf>,
    state: &mut Value,
) -> Result<Vec<PathBuf>> {
    #[cfg(not(target_os = "linux"))]
    {
        let _ = (git, roots, known, state);
        return Ok(Vec::new());
    }
    #[cfg(target_os = "linux")]
    {
        let depth = MAX_DEPTH;
        if state.get("depth").and_then(Value::as_u64) != Some(depth as u64)
            || !state.get("scans").is_some_and(Value::is_object)
        {
            *state = json!({"depth":depth,"scans":{},"next":0});
        }
        let valid: Vec<PathBuf> = roots
            .iter()
            .filter(|r| {
                r.is_absolute()
                    && *r != Path::new("/")
                    && !r
                        .components()
                        .any(|c| matches!(c, std::path::Component::ParentDir))
            })
            .cloned()
            .collect();
        if valid.is_empty() {
            *state = json!({});
            return Ok(Vec::new());
        }
        let mut scans = state.get("scans").cloned().unwrap_or_else(|| json!({}));
        let mut next =
            state.get("next").and_then(Value::as_u64).unwrap_or(0) as usize % valid.len();
        let deadline = Instant::now() + MAX_SECONDS;
        let mut work = 0usize;
        let mut probes = 0usize;
        let mut inactive = HashSet::new();
        let mut found = Vec::new();
        while work < MAX_ENTRIES
            && probes < MAX_CANDIDATES
            && inactive.len() < valid.len()
            && Instant::now() < deadline
        {
            let idx = next;
            next = (idx + 1) % valid.len();
            if inactive.contains(&idx) {
                work += 1;
                continue;
            }
            let root = &valid[idx];
            let scan = scans
                .as_object_mut()
                .context("discovery scans invalid")?
                .entry(root.to_string_lossy().to_string())
                .or_insert_with(|| json!({}));
            if !scan.is_object() {
                *scan = json!({});
            }
            if scan.get("rescan_at").and_then(Value::as_u64).unwrap_or(0) > now_secs() {
                inactive.insert(idx);
                work += 1;
                continue;
            }
            let Some(stack) = scan.get_mut("stack").and_then(Value::as_array_mut) else {
                scan["stack"] = json!([{"path":"."}]);
                continue;
            };
            if stack.is_empty() {
                scan["stack"] = json!([{"path":"."}]);
                continue;
            }
            let frame = stack.last_mut().unwrap();
            let saved = Path::new(frame["path"].as_str().unwrap_or("."));
            if saved.components().any(|part| {
                !matches!(
                    part,
                    std::path::Component::CurDir | std::path::Component::Normal(_)
                )
            }) {
                stack.pop();
                work += 1;
                continue;
            }
            let rel: PathBuf = saved
                .components()
                .filter(|part| !matches!(part, std::path::Component::CurDir))
                .collect();
            let anchor = match open_anchor(root) {
                Ok(v) => v,
                Err(_) => {
                    stack.pop();
                    work += 1;
                    continue;
                }
            };
            if !crate::linux_worker::is_btrfs(&anchor).unwrap_or(false) {
                inactive.insert(idx);
                work += 1;
                continue;
            }
            let mut dir = anchor;
            let mut good = true;
            for c in rel.components() {
                if let std::path::Component::Normal(s) = c {
                    match child_dir(dir.as_raw_fd(), s.as_bytes()) {
                        Ok(v) => dir = v,
                        Err(_) => {
                            good = false;
                            break;
                        }
                    }
                }
            }
            if !good {
                stack.pop();
                work += 1;
                continue;
            }
            let meta = dir.metadata()?;
            let stamp = json!([meta.dev(), meta.ino(), meta.mtime(), meta.ctime()]);
            if frame.get("stamp") != Some(&stamp) {
                *frame = json!({"path":rel.to_string_lossy(),"stamp":stamp});
            }
            if frame.get("cookie").is_none() {
                frame["cookie"] = json!(0);
                work += 1;
                match fs::symlink_metadata(root.join(&rel).join(".git")) {
                    Err(e) if e.kind() == io::ErrorKind::NotFound => {
                        if rel.components().count() >= depth {
                            stack.pop();
                        }
                    }
                    Err(_) => {
                        stack.pop();
                    }
                    Ok(m) => {
                        stack.pop();
                        if m.is_file() {
                            probes += 1;
                            let path = if rel.as_os_str().is_empty() {
                                root.to_owned()
                            } else {
                                root.join(&rel)
                            };
                            if let Ok(Some(_)) = verify_candidate(
                                git,
                                &path,
                                dir.as_raw_fd(),
                                &valid,
                                known,
                                deadline,
                            ) {
                                if !found.contains(&path) {
                                    found.push(path);
                                }
                            }
                        }
                    }
                }
            } else {
                let cookie = frame["cookie"].as_i64().unwrap_or(0);
                let mut budget = MAX_ENTRIES - work;
                if valid.len() - inactive.len() > 1 {
                    budget = budget.min(ENTRIES_PER_ROOT_TURN);
                }
                match next_child(
                    dir.as_raw_fd(),
                    cookie,
                    budget,
                    rel.components().count() + 1 == depth,
                    deadline,
                ) {
                    Ok((name, cookie, used, done)) => {
                        work += used.max(1);
                        frame["cookie"] = json!(cookie);
                        if let Some(name) = name {
                            stack.push(json!({"path":rel.join(name).to_string_lossy()}));
                        } else if done {
                            stack.pop();
                        }
                    }
                    Err(_) => {
                        stack.pop();
                        work += 1
                    }
                }
            }
            if stack.is_empty() {
                scan.as_object_mut().unwrap().clear();
                scan["rescan_at"] = json!(now_secs() + RESCAN_SECONDS);
                inactive.insert(idx);
            }
        }
        state["next"] = json!(next);
        state["scans"] = scans;
        Ok(found)
    }
}

#[cfg(target_os = "linux")]
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn invalid_cursor_shapes_restart_discovery() {
        let root = tempfile::tempdir().unwrap();
        let roots = vec![root.path().to_owned()];
        let known = HashSet::new();
        let invalid = json!({root.path().to_str().unwrap(): 4});
        for scans in [json!(false), invalid] {
            let mut cursor = json!({"depth": MAX_DEPTH, "scans": scans});
            let found = discover(Path::new("/usr/bin/git"), &roots, &known, &mut cursor).unwrap();
            assert!(found.is_empty());
            assert!(cursor["scans"][root.path().to_str().unwrap()].is_object());
        }
    }

    #[test]
    fn leaf_lookahead_handles_only_missing_markers() {
        use std::os::unix::fs::symlink;

        let root = tempfile::tempdir().unwrap();
        let child = root.path().join("work");
        fs::create_dir(&child).unwrap();
        let parent = open_anchor(root.path()).unwrap();
        let missing = || leaf_marker_missing(parent.as_raw_fd(), "work");
        assert!(missing());
        let marker = child.join(".git");
        symlink("missing-target", &marker).unwrap();
        assert!(!missing());
        fs::remove_file(&marker).unwrap();
        fs::write(&marker, b"gitdir: ../elsewhere").unwrap();
        assert!(!missing());
        fs::remove_file(&marker).unwrap();
        fs::create_dir(&marker).unwrap();
        assert!(!missing());

        symlink("work", root.path().join("alias")).unwrap();
        assert!(!leaf_marker_missing(parent.as_raw_fd(), "alias"));
    }

    #[test]
    fn child_dirs_require_search_permission_and_safe_type() {
        use std::os::unix::fs::{symlink, PermissionsExt};

        let root = tempfile::tempdir().unwrap();
        let trusted = root.path().join("trusted");
        fs::create_dir(&trusted).unwrap();
        fs::set_permissions(&trusted, fs::Permissions::from_mode(0o700)).unwrap();
        let anchor = open_anchor(root.path()).unwrap();
        let open = |name: &[u8]| child_dir(anchor.as_raw_fd(), name);
        assert_eq!(
            open(b"trusted").unwrap().metadata().unwrap().ino(),
            trusted.metadata().unwrap().ino()
        );
        symlink(&trusted, root.path().join("link")).unwrap();
        assert_eq!(open(b"link").unwrap_err().raw_os_error(), Some(libc::ELOOP));
        fs::write(root.path().join("regular"), b"data").unwrap();
        let fifo = CString::new(root.path().join("fifo").as_os_str().as_bytes()).unwrap();
        assert_eq!(unsafe { libc::mkfifo(fifo.as_ptr(), 0o600) }, 0);
        for name in [b"regular".as_slice(), b"fifo"] {
            assert_eq!(open(name).unwrap_err().raw_os_error(), Some(libc::ENOTDIR));
        }
        fs::set_permissions(&trusted, fs::Permissions::from_mode(0o770)).unwrap();
        assert_eq!(
            open(b"trusted").unwrap_err().raw_os_error(),
            Some(libc::EACCES)
        );
        if unsafe { libc::geteuid() } != 0 {
            fs::set_permissions(&trusted, fs::Permissions::from_mode(0o400)).unwrap();
            assert_eq!(
                open(b"trusted").unwrap_err().raw_os_error(),
                Some(libc::EACCES)
            );
        }
    }

    #[test]
    fn pointer_parent_resolution() {
        assert_eq!(
            git_pointer(Path::new("/a/b"), b"../.git/worktrees/x"),
            Some(PathBuf::from("/a/.git/worktrees/x"))
        );
        assert_eq!(
            git_pointer(Path::new("/a/b"), b"../../../../tmp/x"),
            Some(PathBuf::from("/tmp/x"))
        );
    }
    #[test]
    fn invalid_relative_component_is_rejected() {
        assert!(git_pointer(Path::new("/a/b"), b"x/../../secret").is_none());
        assert!(git_pointer(Path::new("/a/b"), b"../../common").is_some());
        assert!(git_pointer(Path::new("/a/b"), b"/absolute/path").is_some());
    }
}
