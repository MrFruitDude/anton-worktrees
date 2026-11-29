//! Publish a private file using one pinned destination directory.
use anyhow::{bail, ensure, Context, Result};
use rustix::fs::{
    fstat, fsync, mkdirat, open, openat, renameat_with, statat, unlinkat, AtFlags, Mode, OFlags,
    RenameFlags,
};
use rustix::io::Errno;
use std::ffi::OsString;
use std::fs::File;
use std::io::Read;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

const DIRECTORY: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::CLOEXEC);
const STAGED_FILE: &str = "output";

pub(super) struct PendingFile {
    staging: StagingDirectory,
    file: File,
    destination: PathBuf,
    name: OsString,
}

impl PendingFile {
    pub(super) fn new(dest: &Path) -> Result<Self> {
        let name = dest.file_name().context("destination must name a file")?;
        ensure!(
            dest.as_os_str()
                .as_bytes()
                .rsplit(|&byte| byte == b'/')
                .next()
                == Some(name.as_bytes()),
            "destination must name a file"
        );
        let parent_path = dest
            .parent()
            .filter(|path| !path.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        let parent = File::from(
            open(parent_path, DIRECTORY, Mode::empty()).with_context(|| {
                format!("opening destination directory {}", parent_path.display())
            })?,
        );
        match statat(&parent, name, AtFlags::SYMLINK_NOFOLLOW) {
            Ok(_) => bail!("destination exists: {}", dest.display()),
            Err(Errno::NOENT) => {}
            Err(error) => return Err(error).context("checking destination"),
        }
        let mut staging = StagingDirectory::new(parent)?;
        let file = File::from(
            openat(
                staging.directory(),
                STAGED_FILE,
                OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                Mode::RUSR | Mode::WUSR,
            )
            .context("creating private staging file")?,
        );
        staging.has_file = true;
        ensure!(
            file.metadata()?.mode() & 0o077 == 0,
            "staged file is not private"
        );
        Ok(Self {
            staging,
            file,
            destination: dest.to_owned(),
            name: name.to_owned(),
        })
    }

    pub(super) fn file(&self) -> &File {
        &self.file
    }

    pub(super) fn publish(mut self) -> Result<()> {
        self.file.sync_all().context("syncing staged file")?;
        match renameat_with(
            self.staging.directory(),
            STAGED_FILE,
            &self.staging.parent,
            &self.name,
            RenameFlags::NOREPLACE,
        ) {
            Ok(()) => self.staging.has_file = false,
            Err(Errno::NOSYS | Errno::INVAL | Errno::OPNOTSUPP) => rustix::fs::linkat(
                self.staging.directory(),
                STAGED_FILE,
                &self.staging.parent,
                &self.name,
                AtFlags::empty(),
            )
            .with_context(|| format!("publishing {}", self.destination.display()))?,
            Err(error) => {
                return Err(error)
                    .with_context(|| format!("publishing {}", self.destination.display()))
            }
        }
        let cleanup = self.staging.cleanup();
        // Rust uses F_FULLFSYNC for File::sync_all on macOS. Use POSIX
        // fsync for the parent directory's namespace metadata.
        fsync(&self.staging.parent).with_context(|| {
            format!(
                "published {} in its originally opened parent, but durability could not be confirmed",
                self.destination.display()
            )
        })?;
        cleanup.with_context(|| {
            format!(
                "published {}, but staging cleanup failed",
                self.destination.display()
            )
        })
    }
}

struct StagingDirectory {
    parent: File,
    name: String,
    directory: Option<File>,
    has_file: bool,
    removed: bool,
}

impl StagingDirectory {
    fn new(parent: File) -> Result<Self> {
        let mut random = File::open("/dev/urandom")?;
        for _ in 0..16 {
            let mut bytes = [0; 16];
            random.read_exact(&mut bytes)?;
            let name = format!(".anton-{:032x}", u128::from_ne_bytes(bytes));
            match mkdirat(&parent, name.as_str(), Mode::RWXU) {
                Err(Errno::EXIST) => continue,
                Err(error) => return Err(error).context("creating a private staging directory"),
                Ok(()) => {}
            }
            let mut staging = Self {
                parent,
                name,
                directory: None,
                has_file: false,
                removed: false,
            };
            let directory = File::from(
                openat(
                    &staging.parent,
                    staging.name.as_str(),
                    DIRECTORY | OFlags::NOFOLLOW,
                    Mode::empty(),
                )
                .context("opening private staging directory")?,
            );
            staging.directory = Some(directory);
            let metadata = staging.directory().metadata()?;
            // A destination filesystem must actually enforce the requested mode.
            ensure!(
                metadata.uid() == unsafe { libc::geteuid() } && metadata.mode() & 0o077 == 0,
                "staging directory is not private"
            );
            return Ok(staging);
        }
        bail!("could not allocate a private staging directory")
    }

    fn directory(&self) -> &File {
        self.directory.as_ref().expect("staging directory opened")
    }

    fn cleanup(&mut self) -> Result<()> {
        if self.removed {
            return Ok(());
        }
        if self.has_file {
            match unlinkat(self.directory(), STAGED_FILE, AtFlags::empty()) {
                Ok(()) | Err(Errno::NOENT) => {}
                Err(error) => return Err(error).context("removing staged file"),
            }
            self.has_file = false;
        }
        if let Some(directory) = &self.directory {
            let pinned = fstat(directory)?;
            match statat(&self.parent, self.name.as_str(), AtFlags::SYMLINK_NOFOLLOW) {
                Ok(current)
                    if current.st_ino == pinned.st_ino && current.st_dev == pinned.st_dev => {}
                Ok(_) => bail!("staging directory was replaced"),
                Err(Errno::NOENT) => bail!("staging directory was moved"),
                Err(error) => {
                    return Err(error).context("checking staging directory before cleanup")
                }
            }
        }
        match unlinkat(&self.parent, self.name.as_str(), AtFlags::REMOVEDIR) {
            Ok(()) | Err(Errno::NOENT) => {}
            Err(error) => return Err(error).context("removing staging directory"),
        }
        self.removed = true;
        Ok(())
    }
}

impl Drop for StagingDirectory {
    fn drop(&mut self) {
        let _ = self.cleanup();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::io::Write;
    use std::os::unix::fs::{symlink, PermissionsExt};

    #[test]
    fn publication_and_cleanup_use_the_original_parent_after_rename() -> Result<()> {
        let root = tempfile::tempdir()?;
        let parent = root.path().join("parent");
        let renamed = root.path().join("renamed");
        let replacement = root.path().join("replacement");
        fs::create_dir(&parent)?;
        fs::create_dir(&replacement)?;

        let pending = PendingFile::new(&parent.join("out"))?;
        pending.file().write_all(b"contents")?;
        fs::rename(&parent, &renamed)?;
        symlink(&replacement, &parent)?;
        pending.publish()?;

        assert_eq!(fs::read(renamed.join("out"))?, b"contents");
        assert_eq!(
            fs::metadata(renamed.join("out"))?.permissions().mode() & 0o077,
            0
        );
        assert_eq!(fs::read_dir(renamed)?.count(), 1);
        assert_eq!(fs::read_dir(replacement)?.count(), 0);
        Ok(())
    }

    #[test]
    fn existing_and_racing_destinations_are_preserved() -> Result<()> {
        let root = tempfile::tempdir()?;
        let dest = root.path().join("out");
        let pending = PendingFile::new(&dest)?;
        pending.file().write_all(b"staged")?;
        symlink("missing", &dest)?;

        assert!(pending.publish().is_err());
        assert!(PendingFile::new(&dest).is_err());
        assert_eq!(fs::read_link(&dest)?, Path::new("missing"));
        assert!(!root.path().join("missing").exists());
        assert_eq!(fs::read_dir(root.path())?.count(), 1);
        Ok(())
    }

    #[test]
    fn abandoned_staging_is_removed() -> Result<()> {
        let root = tempfile::tempdir()?;
        let dest = root.path().join("out");
        let pending = PendingFile::new(&dest)?;
        pending.file().write_all(b"unpublished")?;
        drop(pending);

        assert_eq!(fs::read_dir(root.path())?.count(), 0);
        Ok(())
    }
}
