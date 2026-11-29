//! Move one verified APFS snapshot into a worktree registered by ordinary Git.
//! All callers of this research helper use a private temporary directory.
use std::env;
use std::ffi::{CString, OsStr};
use std::fs::{self, OpenOptions};
use std::io::{self, ErrorKind};
use std::os::fd::AsRawFd;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

const O_NOFOLLOW: i32 = 0x100;
const O_DIRECTORY: i32 = 0x100000;
const RENAME_EXCL: u32 = 4;
const CLONE_NOFOLLOW: u32 = 1;
unsafe extern "C" {
    fn clonefile(src: *const i8, dst: *const i8, flags: u32) -> i32;
    fn renameatx_np(from: i32, name: *const i8, to: i32, newname: *const i8, flags: u32) -> i32;
}

fn c(value: &OsStr) -> io::Result<CString> {
    Ok(CString::new(value.as_bytes())?)
}
fn checked(result: i32) -> io::Result<()> {
    if result == 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}
fn run() -> io::Result<()> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [command, from, to] = &args[..] else {
        return Err(ErrorKind::InvalidInput.into());
    };
    let src = Path::new(from);
    let dst = Path::new(to);
    if !src.is_absolute() || !dst.is_absolute() || !src.symlink_metadata()?.is_dir() {
        return Err(ErrorKind::InvalidInput.into());
    }
    if command == "stage" {
        return checked(unsafe { clonefile(c(from)?.as_ptr(), c(to)?.as_ptr(), CLONE_NOFOLLOW) });
    }
    if command != "publish" {
        return Err(ErrorKind::InvalidInput.into());
    }
    let opendir = |p: &Path| {
        OpenOptions::new()
            .read(true)
            .custom_flags(O_DIRECTORY | O_NOFOLLOW)
            .open(p)
    };
    let from_fd = opendir(src)?;
    let to_fd = opendir(dst)?;
    if !fs::symlink_metadata(dst.join(".git"))?.is_file() {
        return Err(ErrorKind::InvalidInput.into());
    }
    let names = fs::read_dir(src)?
        .map(|entry| entry.map(|e| e.file_name()))
        .collect::<Result<Vec<_>, _>>()?;
    for name in &names {
        if name == ".git" {
            return Err(ErrorKind::InvalidInput.into());
        }
    }
    for name in names {
        let raw = c(&name)?;
        checked(unsafe {
            renameatx_np(
                from_fd.as_raw_fd(),
                raw.as_ptr(),
                to_fd.as_raw_fd(),
                raw.as_ptr(),
                RENAME_EXCL,
            )
        })?;
    }
    Ok(())
}
fn main() {
    if let Err(error) = run() {
        eprintln!("{error}");
        std::process::exit(1);
    }
}
