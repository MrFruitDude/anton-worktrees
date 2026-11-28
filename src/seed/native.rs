#[cfg(target_os = "macos")]
#[path = "native_mac.rs"]
mod native_mac;
use anyhow::{bail, ensure, Result};
#[cfg(target_os = "linux")]
use std::os::unix::fs::MetadataExt;
use std::{ffi::CString, fs, io, os::unix::ffi::OsStrExt, path::Path};

fn c(path: &Path) -> Result<CString> {
    Ok(CString::new(path.as_os_str().as_bytes())?)
}

fn check(status: libc::c_int) -> Result<()> {
    if status != 0 {
        return Err(io::Error::last_os_error().into());
    }
    Ok(())
}

pub(super) fn rename(source: &Path, target: &Path) -> Result<()> {
    rename_into(source, libc::AT_FDCWD, target.as_os_str())
}

pub(super) fn rename_into(
    source: &Path,
    directory: libc::c_int,
    name: &std::ffi::OsStr,
) -> Result<()> {
    let source = c(source)?;
    let target = CString::new(name.as_bytes())?;
    #[cfg(all(target_os = "linux", not(target_env = "musl")))]
    unsafe {
        check(libc::renameat2(
            libc::AT_FDCWD,
            source.as_ptr(),
            directory,
            target.as_ptr(),
            1,
        ))
    }
    #[cfg(all(target_os = "linux", target_env = "musl"))]
    unsafe {
        // Rust's bundled static musl lacks the renameat2 symbol. The same
        // kernel operation still publishes exclusively and fails on collisions.
        check(libc::syscall(
            libc::SYS_renameat2,
            libc::c_long::from(libc::AT_FDCWD),
            source.as_ptr(),
            libc::c_long::from(directory),
            target.as_ptr(),
            libc::c_long::from(libc::RENAME_NOREPLACE),
        ) as libc::c_int)
    }
    #[cfg(target_os = "macos")]
    unsafe {
        check(libc::renameatx_np(
            libc::AT_FDCWD,
            source.as_ptr(),
            directory,
            target.as_ptr(),
            4,
        ))
    }
}

pub(super) fn no_acl(path: &Path) -> Result<()> {
    let path = c(path)?;
    #[cfg(target_os = "linux")]
    for name in [c"system.posix_acl_access", c"system.posix_acl_default"] {
        let size =
            unsafe { libc::lgetxattr(path.as_ptr(), name.as_ptr(), std::ptr::null_mut(), 0) };
        ensure!(
            size < 0 && io::Error::last_os_error().raw_os_error() == Some(libc::ENODATA),
            "ACL or unknown ACL state"
        );
    }
    #[cfg(target_os = "macos")]
    unsafe {
        unsafe extern "C" {
            fn acl_get_link_np(path: *const libc::c_char, kind: libc::c_int) -> *mut libc::c_void;
            fn acl_free(acl: *mut libc::c_void) -> libc::c_int;
        }
        let acl = acl_get_link_np(path.as_ptr(), 0x100);
        if !acl.is_null() {
            acl_free(acl);
            bail!("extended ACL");
        }
        ensure!(
            io::Error::last_os_error().raw_os_error() == Some(libc::ENOENT),
            "unknown ACL state"
        );
    }
    Ok(())
}

#[cfg(target_os = "macos")]
fn visit(
    path: &Path,
    before: &mut impl FnMut(&Path, &fs::Metadata) -> Result<()>,
    after: &mut impl FnMut(&Path, &fs::Metadata) -> Result<()>,
) -> Result<()> {
    let metadata = fs::symlink_metadata(path)?;
    before(path, &metadata)?;
    if metadata.is_dir() {
        for child in fs::read_dir(path)? {
            visit(&child?.path(), before, after)?;
        }
    }
    after(path, &metadata)
}

#[cfg(target_os = "macos")]
fn unseal_and_stamp(path: &Path, flags: u32, now: libc::timespec) -> Result<()> {
    // Darwin attribute buffers use four-byte alignment and bitmap order.
    #[repr(C, packed(4))]
    struct Attributes {
        created: libc::timespec,
        modified: libc::timespec,
        accessed: libc::timespec,
        flags: u32,
    }
    let mut list = libc::attrlist {
        bitmapcount: libc::ATTR_BIT_MAP_COUNT,
        reserved: 0,
        commonattr: libc::ATTR_CMN_CRTIME
            | libc::ATTR_CMN_MODTIME
            | libc::ATTR_CMN_ACCTIME
            | libc::ATTR_CMN_FLAGS,
        volattr: 0,
        dirattr: 0,
        fileattr: 0,
        forkattr: 0,
    };
    let mut data = Attributes {
        created: now,
        modified: now,
        accessed: now,
        flags,
    };
    check(unsafe {
        libc::setattrlist(
            c(path)?.as_ptr(),
            std::ptr::from_mut(&mut list).cast(),
            std::ptr::from_mut(&mut data).cast(),
            std::mem::size_of::<Attributes>(),
            libc::FSOPT_NOFOLLOW,
        )
    })
}

#[cfg(target_os = "linux")]
mod btrfs {
    use super::*;
    use std::os::fd::AsRawFd;
    use std::os::unix::fs::OpenOptionsExt;

    fn directory(path: &Path) -> Result<fs::File> {
        Ok(fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_DIRECTORY)
            .open(path)?)
    }

    pub(super) fn volume(path: &Path, source: Option<&Path>, operation: u64) -> Result<()> {
        #[repr(C)]
        struct Args {
            fd: i64,
            name: [u8; 4088],
        }
        let parent = directory(path.parent().unwrap())?;
        let source = source.map(directory).transpose()?;
        let mut args = Args {
            fd: source
                .as_ref()
                .map_or(-1, |file| i64::from(file.as_raw_fd())),
            name: [0; 4088],
        };
        let name = path.file_name().unwrap().as_bytes();
        ensure!(name.len() < args.name.len(), "subvolume name too long");
        args.name[..name.len()].copy_from_slice(name);
        check(unsafe { libc::ioctl(parent.as_raw_fd(), (0x50009400 | operation) as _, &args) })
    }

    // A native worktree is an ordinary directory. A writable subvolume here
    // would turn otherwise valid hard links and renames into EXDEV failures.
    pub(super) fn clone_files(source: &Path, target: &Path) -> Result<()> {
        use std::os::unix::fs::{symlink, DirBuilderExt};
        let metadata = fs::symlink_metadata(source)?;
        let kind = metadata.file_type();
        if kind.is_dir() {
            fs::DirBuilder::new()
                .mode(metadata.mode() & 0o777)
                .create(target)?;
            for entry in fs::read_dir(source)? {
                let entry = entry?;
                clone_files(&entry.path(), &target.join(entry.file_name()))?;
            }
        } else if kind.is_file() {
            let from = fs::OpenOptions::new()
                .read(true)
                .custom_flags(libc::O_NOFOLLOW)
                .open(source)?;
            let to = fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(metadata.mode() & 0o777)
                .open(target)?;
            if metadata.len() > 0 {
                // FICLONE copies the complete file inside one filesystem.
                check(unsafe {
                    libc::ioctl(to.as_raw_fd(), 0x40049409u64 as _, from.as_raw_fd())
                })?;
            }
        } else if kind.is_symlink() {
            symlink(fs::read_link(source)?, target)?;
        } else {
            bail!("unexpected file type in Git seed");
        }
        Ok(())
    }

    pub(super) fn flags(path: &Path, set: Option<bool>) -> Result<u64> {
        let file = directory(path)?;
        let mut flags = 0u64;
        check(unsafe { libc::ioctl(file.as_raw_fd(), 0x80089419u64 as _, &mut flags) })?;
        if let Some(readonly) = set {
            flags = if readonly { flags | 2 } else { flags & !2 };
            check(unsafe { libc::ioctl(file.as_raw_fd(), 0x4008941au64 as _, &flags) })?;
        }
        Ok(flags)
    }
}

#[cfg(target_os = "macos")]
fn mac_flags(path: &Path, seal: bool) -> Result<()> {
    use std::os::macos::fs::MetadataExt as MacMetadataExt;
    let change = |path: &Path, metadata: &fs::Metadata| {
        let flags = metadata.st_flags();
        let updated = if seal {
            flags | libc::UF_IMMUTABLE
        } else {
            let remove = libc::UF_IMMUTABLE | libc::UF_APPEND;
            ensure!(
                flags & remove == 0
                    || metadata.is_dir()
                    || std::os::unix::fs::MetadataExt::nlink(metadata) == 1,
                "shared flagged inode"
            );
            flags & !remove
        };
        if updated != flags {
            check(unsafe { libc::lchflags(c(path)?.as_ptr(), updated) })?;
        }
        Ok(())
    };
    if seal {
        visit(path, &mut |_, _| Ok(()), &mut { change })
    } else {
        visit(path, &mut { change }, &mut |_, _| Ok(()))
    }
}

#[cfg(target_os = "macos")]
pub(super) fn clonefile(source: &Path, target: &Path) -> Result<()> {
    check(unsafe { libc::clonefile(c(source)?.as_ptr(), c(target)?.as_ptr(), 3) })
}

pub(super) fn create(path: &Path) -> Result<()> {
    #[cfg(target_os = "linux")]
    btrfs::volume(path, None, 14)?;
    #[cfg(target_os = "macos")]
    fs::create_dir(path)?;
    Ok(())
}

pub(super) fn seal(path: &Path) -> Result<()> {
    #[cfg(target_os = "linux")]
    btrfs::flags(path, Some(true))?;
    #[cfg(target_os = "macos")]
    mac_flags(path, true)?;
    Ok(())
}

pub(super) fn clone(source: &Path, target: &Path, _entries: u32) -> Result<()> {
    let metadata = fs::symlink_metadata(source)?;
    ensure!(metadata.is_dir(), "seed tree is not a directory");
    #[cfg(target_os = "linux")]
    {
        ensure!(btrfs::flags(source, None)? & 2 != 0, "writable seed");
        // Fresh inodes already have creation-time timestamps.
        btrfs::clone_files(source, target)
    }
    #[cfg(target_os = "macos")]
    {
        use std::os::macos::fs::MetadataExt as MacMetadataExt;
        ensure!(metadata.st_flags() & 2 != 0, "unsealed seed");
        clonefile(source, target)?;
        native_mac::prepare(target)
    }
}

pub(super) fn discard(path: &Path) -> Result<()> {
    let metadata = match fs::symlink_metadata(path) {
        Ok(metadata) => metadata,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
        Err(error) => return Err(error.into()),
    };
    if !metadata.is_dir() {
        bail!("temporary checkout is not a directory");
    }
    #[cfg(target_os = "linux")]
    if metadata.ino() == 256 {
        if btrfs::volume(path, None, 15).is_ok() {
            return Ok(());
        }
        if btrfs::flags(path, None)? & 2 != 0 {
            btrfs::flags(path, Some(false))?;
            if btrfs::volume(path, None, 15).is_ok() {
                return Ok(());
            }
        }
    }
    #[cfg(target_os = "macos")]
    mac_flags(path, false)?;
    Ok(fs::remove_dir_all(path)?)
}

#[cfg(all(test, target_os = "macos"))]
#[test]
fn stamping_a_dangling_symlink_preserves_its_missing_target() {
    let dir = tempfile::tempdir().unwrap();
    let missing = dir.path().join("missing");
    let link = dir.path().join("link");
    std::os::unix::fs::symlink(&missing, &link).unwrap();

    let now = libc::timespec {
        tv_sec: 1_700_000_000,
        tv_nsec: 1234,
    };
    unseal_and_stamp(&link, 0, now).unwrap();
    assert_eq!(fs::read_link(&link).unwrap(), missing);
    let error = unseal_and_stamp(&missing, 0, now)
        .unwrap_err()
        .downcast::<io::Error>()
        .unwrap();
    assert_eq!(error.kind(), io::ErrorKind::NotFound);
}
