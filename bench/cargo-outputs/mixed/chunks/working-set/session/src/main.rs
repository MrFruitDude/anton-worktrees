//! Opt-in page-cache learning for a pinned immutable FUSE projection on Linux.
use anyhow::{ensure, Context, Result};
use rustix::fs::{
    fstatfs, fstatvfs, mkdirat, openat2, Mode, OFlags, ResolveFlags, StatVfsMountFlags, CWD,
};
use serde::Deserialize;
use std::{
    env,
    ffi::OsString,
    fs::{self, File},
    io::{self, Read, Write},
    os::{
        fd::{AsRawFd, FromRawFd, OwnedFd, RawFd},
        unix::{
            fs::MetadataExt,
            process::{CommandExt, ExitStatusExt},
        },
    },
    path::{Component, Path, PathBuf},
    process::{Child, Command, ExitStatus, Stdio},
    sync::atomic::{AtomicI32, Ordering::Relaxed},
    time::Instant,
};

const PROFILE_LIMIT: u64 = 1 << 20;
const BYTE_BUDGET: usize = 32 << 20;
const FILE_LIMIT: usize = 4096;
const FILE_SIZE_LIMIT: usize = 256 << 20;
const FUSE_MAGIC: u64 = 0x6573_5546;
const NO_LINKS: ResolveFlags = ResolveFlags::NO_SYMLINKS;
const DIRECTORY: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::CLOEXEC);
const INPUT: OFlags = OFlags::RDONLY
    .union(OFlags::NONBLOCK)
    .union(OFlags::CLOEXEC);

static CHILD_FD: AtomicI32 = AtomicI32::new(-1);
static SIGNAL: AtomicI32 = AtomicI32::new(0);

extern "C" fn forward(signal: libc::c_int) {
    SIGNAL.store(signal, Relaxed);
    send_signal(CHILD_FD.load(Relaxed), signal);
}

fn send_signal(fd: RawFd, signal: i32) {
    if fd >= 0 {
        // A pidfd targets only the launched process even after its PID has been reused.
        unsafe { libc::syscall(libc::SYS_pidfd_send_signal, fd, signal, 0usize, 0u32) };
    }
}

fn install_signals() -> io::Result<()> {
    for signal in [libc::SIGHUP, libc::SIGINT, libc::SIGQUIT, libc::SIGTERM] {
        let installed = unsafe {
            let mut action: libc::sigaction = std::mem::zeroed();
            action.sa_sigaction = forward as *const () as libc::sighandler_t;
            libc::sigemptyset(&mut action.sa_mask);
            libc::sigaction(signal, &action, std::ptr::null_mut())
        };
        if installed == -1 {
            return Err(io::Error::last_os_error());
        }
    }
    Ok(())
}

struct RunningChild {
    child: Child,
    pidfd: Option<OwnedFd>,
}

fn spawn(command: &mut Command) -> io::Result<RunningChild> {
    let child = command.spawn()?;
    let fd = unsafe { libc::syscall(libc::SYS_pidfd_open, child.id(), 0u32) as RawFd };
    let pidfd = (fd >= 0).then(|| unsafe { OwnedFd::from_raw_fd(fd) });
    CHILD_FD.store(fd, Relaxed);
    let pending = SIGNAL.load(Relaxed);
    if pending != 0 {
        send_signal(fd, pending);
    }
    Ok(RunningChild { child, pidfd })
}

fn wait(mut running: RunningChild) -> io::Result<ExitStatus> {
    let status = running.child.wait();
    CHILD_FD.store(-1, Relaxed);
    drop(running.pidfd);
    status
}

fn finish_with_signal(signal: i32) -> ! {
    unsafe {
        libc::signal(signal, libc::SIG_DFL);
        libc::raise(signal);
    }
    std::process::exit(128 + signal);
}

fn bytes_bounded(mut input: impl Read) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    input
        .by_ref()
        .take(PROFILE_LIMIT + 1)
        .read_to_end(&mut bytes)?;
    ensure!(
        bytes.len() as u64 <= PROFILE_LIMIT,
        "profile exceeds size limit"
    );
    Ok(bytes)
}

#[derive(Deserialize)]
struct Profile {
    generation: String,
    page_size: usize,
    files_examined: usize,
    files: Vec<Selection>,
}

#[derive(Deserialize)]
struct Selection {
    path: PathBuf,
    size: usize,
    spans: Vec<(usize, usize)>,
}

fn validate(bytes: &[u8], generation: &str) -> Result<()> {
    let profile: Profile = serde_json::from_slice(bytes).context("invalid profile JSON")?;
    let page = unsafe { libc::sysconf(libc::_SC_PAGESIZE) };
    ensure!(
        page > 0 && profile.generation == generation && profile.page_size == page as usize,
        "profile generation or page size differs"
    );
    ensure!(
        !profile.files.is_empty()
            && profile.files.len() <= profile.files_examined
            && profile.files_examined <= FILE_LIMIT,
        "invalid profile file count"
    );
    let page = page as usize;
    let mut previous = None;
    let mut total = 0;
    for selection in &profile.files {
        ensure!(
            selection.path.components().count() > 0
                && selection
                    .path
                    .components()
                    .all(|part| matches!(part, Component::Normal(_)))
                && previous.is_none_or(|path| path < &selection.path)
                && selection.size <= FILE_SIZE_LIMIT
                && !selection.spans.is_empty(),
            "invalid profile entry"
        );
        previous = Some(&selection.path);
        let mut last = 0;
        for &(offset, bytes) in &selection.spans {
            let end = offset.checked_add(bytes).context("span overflow")?;
            ensure!(
                bytes > 0
                    && offset >= last
                    && offset % page == 0
                    && end <= selection.size
                    && (end % page == 0 || end == selection.size)
                    && bytes <= BYTE_BUDGET - total,
                "invalid profile span"
            );
            last = end;
            total += bytes;
        }
    }
    Ok(())
}

fn descriptor_path(fd: RawFd) -> PathBuf {
    PathBuf::from(format!("/proc/self/fd/{fd}"))
}

fn effective_uid() -> u32 {
    unsafe { libc::geteuid() }
}

struct Session {
    helper: PathBuf,
    projection: PathBuf,
    generation: String,
    cache_dir: File,
    name: String,
}

impl Session {
    fn open(cache: &Path, generation: &str, projection: PathBuf, helper: PathBuf) -> Result<Self> {
        let identifier = generation.as_bytes();
        ensure!(
            (1..=128).contains(&identifier.len())
                && identifier[0].is_ascii_alphanumeric()
                && identifier
                    .iter()
                    .all(|byte| byte.is_ascii_alphanumeric() || b"._-".contains(byte)),
            "invalid generation token"
        );
        let tree = projection
            .parent()
            .and_then(Path::file_name)
            .and_then(|name| name.to_str());
        ensure!(
            projection.file_name().is_some_and(|name| name == "target")
                && tree
                    .and_then(|name| name.strip_prefix("tree-"))
                    .is_some_and(|number| {
                        (2..=6).contains(&number.len())
                            && number.bytes().all(|byte| byte.is_ascii_digit())
                    }),
            "expected a tree-NN/target projection"
        );
        let mounted = openat2(CWD, &projection, DIRECTORY, Mode::empty(), NO_LINKS)?;
        ensure!(
            fstatfs(&mounted)?.f_type as u64 == FUSE_MAGIC
                && fstatvfs(&mounted)?
                    .f_flag
                    .contains(StatVfsMountFlags::RDONLY),
            "projection is not a read-only FUSE filesystem"
        );

        let absolute = env::current_dir()?.join(cache);
        let parent = absolute.parent().context("cache directory has no parent")?;
        let leaf = absolute
            .file_name()
            .context("cache directory has no name")?;
        let container = openat2(CWD, parent, DIRECTORY, Mode::empty(), NO_LINKS)?;
        let cache_dir = match openat2(&container, leaf, DIRECTORY, Mode::empty(), NO_LINKS) {
            Ok(dir) => dir,
            Err(rustix::io::Errno::NOENT) => {
                match mkdirat(&container, leaf, Mode::from_bits_truncate(0o700)) {
                    Ok(()) | Err(rustix::io::Errno::EXIST) => {}
                    Err(error) => return Err(error.into()),
                }
                openat2(&container, leaf, DIRECTORY, Mode::empty(), NO_LINKS)?
            }
            Err(error) => return Err(error.into()),
        };
        let cache_dir = File::from(cache_dir);
        let metadata = cache_dir.metadata()?;
        ensure!(
            metadata.uid() == effective_uid() && metadata.mode() & 0o7777 == 0o700,
            "cache directory must be owned by this user with mode 0700"
        );
        let name = format!("v1-{generation}-{}.json", tree.unwrap());
        Ok(Self {
            helper,
            projection,
            generation: generation.into(),
            cache_dir,
            name,
        })
    }

    fn command(&self, action: &str) -> Command {
        let mut child = Command::new(&self.helper);
        child
            .arg(action)
            .arg(&self.projection)
            .arg(&self.generation)
            .stdin(Stdio::null())
            .stderr(Stdio::null())
            .stdout(Stdio::piped());
        child
    }

    fn read_profile(&self) -> Result<Option<File>> {
        let mut profile = match openat2(
            &self.cache_dir,
            self.name.as_str(),
            INPUT,
            Mode::empty(),
            NO_LINKS,
        ) {
            Ok(file) => File::from(file),
            Err(rustix::io::Errno::NOENT) => return Ok(None),
            Err(error) => return Err(error.into()),
        };
        let metadata = profile.metadata()?;
        ensure!(
            metadata.is_file()
                && metadata.nlink() == 1
                && metadata.uid() == effective_uid()
                && metadata.mode() & 0o7777 == 0o600
                && metadata.len() <= PROFILE_LIMIT,
            "unsafe cached profile permissions or size"
        );
        validate(&bytes_bounded(&mut profile)?, &self.generation)?;
        Ok(Some(profile))
    }

    fn warm(&self, profile: File) -> Result<()> {
        let fd = profile.as_raw_fd();
        let mut command = self.command("warm-exact");
        command.arg(descriptor_path(fd)).stdout(Stdio::null());
        // Pass only this pinned profile descriptor to the helper. The compiler never inherits it.
        unsafe {
            command.pre_exec(move || {
                if libc::fcntl(fd, libc::F_SETFD, 0) < 0 {
                    return Err(io::Error::last_os_error());
                }
                Ok(())
            });
        }
        let status = wait(spawn(&mut command)?)?;
        ensure!(status.success(), "prewarm helper failed");
        Ok(())
    }

    fn learn(&self) -> Result<bool> {
        let mut child = spawn(&mut self.command("scan"))?;
        let output = match child.child.stdout.take() {
            Some(stdout) => bytes_bounded(stdout),
            None => Err(anyhow::anyhow!("missing helper stdout")),
        };
        if output.is_err() {
            let _ = child.child.kill();
        }
        let status = wait(child)?;
        ensure!(status.success(), "scan helper failed");
        let output = output?;
        validate(&output, &self.generation)?;
        let directory = descriptor_path(self.cache_dir.as_raw_fd());
        let mut temp = tempfile::NamedTempFile::new_in(&directory)?;
        temp.write_all(&output)?;
        temp.as_file()
            .set_permissions(fs::Permissions::from_mode(0o600))?;
        temp.as_file().sync_all()?;
        match temp.persist_noclobber(directory.join(&self.name)) {
            Ok(_) => {
                self.cache_dir.sync_all()?;
                Ok(true)
            }
            Err(error) if error.error.kind() == io::ErrorKind::AlreadyExists => Ok(false),
            Err(error) => Err(error.error.into()),
        }
    }
}

use std::os::unix::fs::PermissionsExt;

fn trace(event: &str, start: Instant, detail: Option<&str>) {
    if env::var_os("ANTON_READ_SESSION_TRACE").as_deref() == Some("1".as_ref()) {
        let tag = serde_json::json!({
            "event": event, "wall_ms": start.elapsed().as_secs_f64() * 1000.0, "detail": detail
        });
        eprintln!("anton-read-session {tag}");
    }
}

fn run(args: &[OsString]) -> Result<i32> {
    let mut args = args;
    let helper = if args.first().is_some_and(|arg| arg == "--study") {
        let value = args.get(1).context("--study requires a helper path")?;
        args = &args[2..];
        env::current_dir()?.join(value)
    } else {
        env::current_exe()?.with_file_name("anton-working-set-study")
    };
    ensure!(args.len() >= 5 && args[3] == "--",
            "usage: anton-read-session [--study PATH] PROFILE-DIR GENERATION FUSE_ROOT -- COMMAND ARGS...");
    install_signals()?;

    let start = Instant::now();
    let mut learn = None;
    match args[1]
        .to_str()
        .context("non-UTF-8 generation")
        .and_then(|generation| {
            Session::open(
                Path::new(&args[0]),
                generation,
                env::current_dir()?.join(&args[2]),
                helper,
            )
        }) {
        Ok(session) => match session.read_profile() {
            Ok(None) => {
                trace("profile-miss", start, None);
                learn = Some(session);
            }
            Ok(Some(profile)) => match session.warm(profile) {
                Ok(()) => trace("profile-warmed", start, None),
                Err(error) => trace("cache-bypassed", start, Some(&error.to_string())),
            },
            Err(error) => trace("cache-bypassed", start, Some(&error.to_string())),
        },
        Err(error) => trace("cache-bypassed", start, Some(&error.to_string())),
    }
    let signal = SIGNAL.load(Relaxed);
    if signal != 0 {
        finish_with_signal(signal);
    }

    let start = Instant::now();
    let mut command = Command::new(&args[4]);
    command.args(&args[5..]);
    let child = match spawn(&mut command) {
        Ok(child) => child,
        Err(error) => {
            eprintln!("anton-read-session: cannot start command: {error}");
            return Ok(if error.kind() == io::ErrorKind::NotFound {
                127
            } else {
                126
            });
        }
    };
    let status = wait(child)?;
    trace("command-finished", start, None);
    if status.success() && SIGNAL.load(Relaxed) == 0 {
        if let Some(session) = learn {
            let start = Instant::now();
            match session.learn() {
                Ok(true) => trace("profile-published", start, None),
                Ok(false) => trace("profile-retained", start, None),
                Err(error) => trace("learning-skipped", start, Some(&error.to_string())),
            }
        }
    }
    if let Some(signal) = status.signal() {
        finish_with_signal(signal);
    }
    Ok(status.code().unwrap_or(1))
}

fn main() -> std::process::ExitCode {
    match run(&env::args_os().skip(1).collect::<Vec<_>>()) {
        Ok(code) => std::process::ExitCode::from(code as u8),
        Err(error) => {
            eprintln!("anton-read-session: {error:#}");
            std::process::ExitCode::from(2)
        }
    }
}
