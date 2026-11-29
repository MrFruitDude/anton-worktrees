use anyhow::Result;
use std::fs::File;
use std::os::fd::AsRawFd;

pub(crate) struct FileLock(File);

impl FileLock {
    pub(crate) fn acquire(file: File, try_only: bool) -> Result<Option<Self>> {
        let op = libc::LOCK_EX | if try_only { libc::LOCK_NB } else { 0 };
        if unsafe { libc::flock(file.as_raw_fd(), op) } != 0 {
            let e = std::io::Error::last_os_error();
            if try_only && e.kind() == std::io::ErrorKind::WouldBlock {
                return Ok(None);
            }
            return Err(e.into());
        }
        Ok(Some(Self(file)))
    }
}

impl Drop for FileLock {
    fn drop(&mut self) {
        // A concurrently forked child can retain this open file description
        // until exec. Release at the end of the protected operation.
        unsafe {
            libc::flock(self.0.as_raw_fd(), libc::LOCK_UN);
        }
    }
}

#[cfg(test)]
mod lock_tests {
    use super::FileLock;

    #[test]
    fn inherited_descriptor_does_not_extend_the_lock_lifetime() {
        let file = tempfile::NamedTempFile::new().unwrap();
        let held = file.reopen().unwrap();
        let inherited = held.try_clone().unwrap();
        let guard = FileLock::acquire(held, true).unwrap().unwrap();
        assert!(FileLock::acquire(file.reopen().unwrap(), true)
            .unwrap()
            .is_none());
        drop(guard);
        let next = FileLock::acquire(file.reopen().unwrap(), true)
            .unwrap()
            .unwrap();
        drop(inherited);
        assert!(FileLock::acquire(file.reopen().unwrap(), true)
            .unwrap()
            .is_none());
        drop(next);
    }
}
