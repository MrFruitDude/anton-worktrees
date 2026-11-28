//! Apply ordinary checkout metadata to a private APFS directory clone.
//! getattrlistbulk returns names, types and BSD flags in one directory read.
use super::{check, unseal_and_stamp};
use anyhow::{ensure, Context, Result};
use std::ffi::OsStr;
use std::fs::OpenOptions;
use std::os::fd::AsRawFd;
use std::os::unix::{ffi::OsStrExt, fs::OpenOptionsExt};
use std::path::{Path, PathBuf};

const REQUESTED: u32 = libc::ATTR_CMN_RETURNED_ATTRS
    | libc::ATTR_CMN_NAME
    | libc::ATTR_CMN_OBJTYPE
    | libc::ATTR_CMN_FLAGS;

fn word(record: &[u8], offset: usize) -> Result<u32> {
    let bytes = record
        .get(offset..offset + 4)
        .context("short APFS attribute record")?;
    Ok(u32::from_ne_bytes(bytes.try_into()?))
}

fn unlock(path: &Path, flags: u32) -> Result<u32> {
    ensure!(
        flags & libc::UF_IMMUTABLE != 0,
        "unsealed APFS entry: {}",
        path.display()
    );
    Ok(flags & !libc::UF_IMMUTABLE)
}

pub(super) fn prepare(root: &Path) -> Result<()> {
    use std::os::macos::fs::MetadataExt;
    let root_flags = unlock(root, root.symlink_metadata()?.st_flags())?;
    let mut now = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    check(unsafe { libc::clock_gettime(libc::CLOCK_REALTIME, &mut now) })?;
    let mut pending = vec![(PathBuf::from(root), root_flags)];
    let mut buf = vec![0u8; 32 * 1024];
    let mut list = libc::attrlist {
        bitmapcount: libc::ATTR_BIT_MAP_COUNT,
        reserved: 0,
        commonattr: REQUESTED,
        volattr: 0,
        dirattr: 0,
        fileattr: 0,
        forkattr: 0,
    };
    while let Some((dir, dir_flags)) = pending.pop() {
        let file = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW)
            .open(&dir)?;
        loop {
            let count = unsafe {
                libc::getattrlistbulk(
                    file.as_raw_fd(),
                    std::ptr::from_mut(&mut list).cast(),
                    buf.as_mut_ptr().cast(),
                    buf.len(),
                    0,
                )
            };
            if count < 0 {
                return Err(std::io::Error::last_os_error().into());
            }
            if count == 0 {
                break;
            }
            let mut remaining = &buf[..];
            for _ in 0..count {
                // length(4), attribute_set_t(20), attrreference_t(8), type(4), flags(4).
                let length = word(remaining, 0)? as usize;
                let record = remaining
                    .get(..length)
                    .context("truncated APFS attributes")?;
                ensure!(word(record, 4)? == REQUESTED, "missing APFS attributes");
                let offset = 24usize
                    .checked_add(word(record, 24)? as usize)
                    .context("invalid name offset")?;
                let bytes = record
                    .get(offset..)
                    .and_then(|tail| tail.get(..word(record, 28).ok()? as usize))
                    .and_then(|name| name.strip_suffix(&[0]))
                    .context("invalid APFS name")?;
                ensure!(
                    offset >= 40
                        && !bytes.is_empty()
                        && bytes != b"."
                        && bytes != b".."
                        && !bytes.contains(&b'/')
                        && !bytes.contains(&0),
                    "invalid APFS component"
                );
                let path = dir.join(OsStr::from_bytes(bytes));
                let flags = unlock(&path, word(record, 36)?)?;
                match word(record, 32)? {
                    2 => {
                        // VDIR
                        pending.push((path, flags));
                    }
                    1 | 5 => unseal_and_stamp(&path, flags, now)?, // VREG, VLNK
                    _ => anyhow::bail!("unexpected APFS seed entry"),
                }
                remaining = &remaining[length..];
            }
        }
        // Enumeration can update directory atime. Stamp after the final read.
        unseal_and_stamp(&dir, dir_flags, now)?;
    }
    Ok(())
}
