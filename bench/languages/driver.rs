use std::{
    env,
    fs::{self, File, FileTimes, OpenOptions},
    io::{self, Read, Write},
    os::{fd::AsRawFd, unix::fs::OpenOptionsExt},
    path::Path,
    process,
};

#[cfg(target_os = "linux")]
extern "C" {
    fn ioctl(fd: i32, request: std::ffi::c_ulong, ...) -> i32;
}

#[cfg(target_os = "macos")]
#[link(name = "proc")]
extern "C" {
    fn fsync(fd: i32) -> i32;
    fn clonefile(
        source: *const std::ffi::c_char,
        target: *const std::ffi::c_char,
        flags: u32,
    ) -> i32;
    fn proc_pid_rusage(pid: i32, flavor: i32, buffer: *mut std::ffi::c_void) -> i32;
}

fn transfer(clone: bool, source: &Path, target: &Path) -> io::Result<()> {
    let mut input = File::open(source)?;
    let metadata = input.metadata()?;
    let mut options = OpenOptions::new();
    options.write(true).mode(0o600);
    #[cfg(target_os = "macos")]
    if clone {
        use std::{ffi::CString, os::unix::ffi::OsStrExt};
        let source = CString::new(source.as_os_str().as_bytes())?;
        let target = CString::new(target.as_os_str().as_bytes())?;
        if unsafe { clonefile(source.as_ptr(), target.as_ptr(), 0) } != 0 {
            return Err(io::Error::last_os_error());
        }
    }
    options.create_new(!clone || cfg!(target_os = "linux"));
    let mut output = options.open(target)?;
    #[cfg(target_os = "linux")]
    // Linux FICLONE on the benchmark's x86_64 and arm64 architectures.
    if clone && unsafe { ioctl(output.as_raw_fd(), 0x40049409, input.as_raw_fd()) } != 0 {
        return Err(io::Error::last_os_error());
    }
    if !clone {
        let mut buffer = [0; 65536];
        loop {
            let count = match input.read(&mut buffer) {
                Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
                result => result?,
            };
            if count == 0 {
                break;
            }
            output.write_all(&buffer[..count])?;
        }
    }
    use std::os::unix::fs::PermissionsExt;
    output.set_permissions(fs::Permissions::from_mode(
        metadata.permissions().mode() & 0o777,
    ))?;
    output.set_times(FileTimes::new().set_modified(metadata.modified()?))?;
    #[cfg(target_os = "linux")]
    return output.sync_all();
    #[cfg(target_os = "macos")]
    {
        // Rust's sync_all on macOS can request F_FULLFSYNC. Match POSIX fsync.
        if unsafe { fsync(output.as_raw_fd()) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }
}

fn report_io() -> io::Result<()> {
    #[cfg(target_os = "linux")]
    print!("{}", fs::read_to_string("/proc/self/io")?);
    #[cfg(target_os = "macos")]
    {
        // rusage_info_v2 is 16 bytes of UUID followed by 18 UInt64 fields.
        let mut usage = [0u64; 20];
        if unsafe { proc_pid_rusage(process::id() as i32, 2, usage.as_mut_ptr().cast()) } != 0 {
            return Err(io::Error::last_os_error());
        }
        println!("read_bytes: {}\nwrite_bytes: {}", usage[18], usage[19]);
    }
    Ok(())
}

fn main() -> io::Result<()> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    if args.len() < 3 || args.len() % 2 == 0 || (args[0] != "clone" && args[0] != "copy") {
        process::exit(2);
    }
    for pair in args[1..].chunks_exact(2) {
        transfer(args[0] == "clone", Path::new(&pair[0]), Path::new(&pair[1]))?;
    }
    report_io()
}
