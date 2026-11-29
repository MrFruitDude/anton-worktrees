// Disposable macOS benchmark. Observe linked worktrees without changing Git's command path.
use std::collections::{HashMap, HashSet};
use std::env;
use std::ffi::c_void;
use std::fs::{self, File};
use std::io::{self, Write};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Instant;

const GIT: &str = "/opt/homebrew/bin/git";
#[repr(C)]
#[derive(Default)]
struct Event {
    ident: usize,
    filter: i16,
    flags: u16,
    fflags: u32,
    data: isize,
    udata: *mut c_void,
}
unsafe extern "C" {
    fn kqueue() -> i32;
    fn kevent(
        fd: i32,
        add: *const Event,
        count: i32,
        out: *mut Event,
        capacity: i32,
        timeout: *const c_void,
    ) -> i32;
}

struct Watch {
    queue: File,
    files: HashMap<PathBuf, File>,
}

impl Watch {
    fn new() -> io::Result<Self> {
        let fd = unsafe { kqueue() };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(Self {
            queue: unsafe { File::from_raw_fd(fd) },
            files: HashMap::new(),
        })
    }

    fn add(&mut self, path: &Path) -> io::Result<()> {
        let metadata = match path.symlink_metadata() {
            Ok(m) if m.is_file() || m.is_dir() => m,
            Ok(_) => return Ok(()),
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
            Err(e) => return Err(e),
        };
        if let Some(file) = self.files.get(path) {
            if file.metadata()?.ino() == metadata.ino() {
                return Ok(());
            }
        }
        let file = match File::open(path) {
            Ok(f) => f,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
            Err(e) => return Err(e),
        };
        // EVFILT_VNODE, EV_ADD | EV_CLEAR, NOTE_DELETE/WRITE/EXTEND/RENAME/REVOKE.
        let e = Event {
            ident: file.as_raw_fd() as usize,
            filter: -4,
            flags: 0x21,
            fflags: 0x67,
            ..Default::default()
        };
        if unsafe {
            kevent(
                self.queue.as_raw_fd(),
                &e,
                1,
                std::ptr::null_mut(),
                0,
                std::ptr::null(),
            )
        } < 0
        {
            return Err(io::Error::last_os_error());
        }
        self.files.insert(path.to_path_buf(), file);
        Ok(())
    }

    fn changed(&self) -> io::Result<()> {
        let mut e = Event::default();
        loop {
            if unsafe {
                kevent(
                    self.queue.as_raw_fd(),
                    std::ptr::null(),
                    0,
                    &mut e,
                    1,
                    std::ptr::null(),
                )
            } > 0
            {
                return Ok(());
            }
            let error = io::Error::last_os_error();
            if error.kind() != io::ErrorKind::Interrupted {
                return Err(error);
            }
        }
    }
}

fn git(path: &Path, args: &[&str]) -> io::Result<std::process::Output> {
    Command::new(GIT).arg("-C").arg(path).args(args).output()
}

fn main() -> io::Result<()> {
    let root = fs::canonicalize(env::args_os().nth(1).expect("disposable profile root"))?;
    let admin_root = root.join("fixture/.git/worktrees");
    let base = root.join("profile/worktrees/fixture");
    let mut watch = Watch::new()?;
    let mut done = HashSet::new();
    let mut log = File::create(root.join("watcher.jsonl"))?;
    let mut ready = false;
    loop {
        // Install each watch before checking for the next component. Git can publish
        // the folder, its pointer, and the admin back-link in separate operations.
        for p in [
            root.clone(),
            root.join("profile"),
            root.join("profile/worktrees"),
            base.clone(),
            root.join("fixture/.git"),
            admin_root.clone(),
        ] {
            watch.add(&p)?;
        }
        if let Ok(entries) = fs::read_dir(&base) {
            for entry in entries.flatten() {
                let path = entry.path();
                if done.contains(&path) || !entry.file_type()?.is_dir() {
                    continue;
                }
                let name = entry.file_name();
                let Some(name) = name.to_str() else { continue };
                if name.is_empty()
                    || name.starts_with('.')
                    || !name
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
                {
                    continue;
                }
                watch.add(&path)?;
                let pointer = path.join(".git");
                watch.add(&pointer)?;
                let Ok(text) = fs::read_to_string(&pointer) else {
                    continue;
                };
                let Some(admin) = text.trim_end().strip_prefix("gitdir: ") else {
                    continue;
                };
                let Ok(admin) = path.join(admin).canonicalize() else {
                    continue;
                };
                if admin.parent() != Some(admin_root.as_path()) {
                    continue;
                }
                watch.add(&admin)?;
                let back = admin.join("gitdir");
                watch.add(&back)?;
                let Ok(backref) = fs::read_to_string(&back) else {
                    continue;
                };
                if admin.join(backref.trim_end()).canonicalize().ok().as_ref() != Some(&pointer)
                    || !admin.join("HEAD").is_file()
                {
                    continue;
                }
                let start = Instant::now();
                let config = git(&path, &["config", "--type=bool", "--get", "core.fsmonitor"])?;
                if !config.status.success() || config.stdout != b"true\n" {
                    continue;
                }
                let launch = git(&path, &["fsmonitor--daemon", "start"])?;
                let status = git(&path, &["fsmonitor--daemon", "status"])?;
                writeln!(
                    log,
                    "{{\"worktree\":\"{name}\",\"started\":{},\"running\":{},\"ms\":{:.3}}}",
                    launch.status.success(),
                    status.status.success(),
                    start.elapsed().as_secs_f64() * 1000.
                )?;
                if status.status.success() {
                    watch
                        .files
                        .retain(|p, _| !p.starts_with(&path) && !p.starts_with(&admin));
                    done.insert(path);
                }
            }
        }
        if !ready {
            fs::write(root.join("watcher-ready"), b"ready\n")?;
            ready = true;
        }
        watch.changed()?;
    }
}
