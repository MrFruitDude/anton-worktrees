//! Optional sharing during cold warm only. Git has already populated a private
//! tree. All writable descriptors and both temporary clones live in staging.
use anyhow::{ensure, Result};
use std::{
    ffi::{CStr, CString},
    fs::File,
    io, mem,
    os::{
        fd::{AsRawFd, FromRawFd},
        unix::{
            ffi::OsStrExt,
            fs::{FileExt, MetadataExt},
        },
    },
    path::Path,
    ptr,
    time::{Duration, Instant},
};

const MAX_BYTES: u64 = 128 << 20;
const MAX_FILE: u64 = 16 << 20;
const MIN_FILE: u64 = 4 << 10;
const MAX_FILES: usize = 8192;
const MAX_ROWS: usize = 8192;
const TIME: Duration = Duration::from_secs(10);
const TIMES: u32 = libc::ATTR_CMN_CRTIME
    | libc::ATTR_CMN_MODTIME
    | libc::ATTR_CMN_ACCTIME
    | libc::ATTR_CMN_BKUPTIME
    | libc::ATTR_CMN_ADDEDTIME;
const OTHER: u32 =
    libc::ATTR_CMN_SCRIPT | libc::ATTR_CMN_FNDRINFO | libc::ATTR_CMN_DATA_PROTECT_FLAGS;

fn check(rc: i32) -> io::Result<()> {
    if rc == -1 {
        Err(io::Error::last_os_error())
    } else {
        Ok(())
    }
}

fn open(dir: i32, name: &CStr, flags: i32) -> io::Result<File> {
    let fd = unsafe {
        libc::openat(
            dir,
            name.as_ptr(),
            flags | libc::O_CLOEXEC | libc::O_NOFOLLOW_ANY | libc::O_NONBLOCK,
        )
    };
    check(fd)?;
    Ok(unsafe { File::from_raw_fd(fd) })
}

fn no_acl(file: &File) -> bool {
    unsafe extern "C" {
        fn acl_get_fd_np(fd: i32, kind: i32) -> *mut libc::c_void;
        fn acl_free(p: *mut libc::c_void) -> i32;
    }
    let acl = unsafe { acl_get_fd_np(file.as_raw_fd(), 0x100) }; // ACL_TYPE_EXTENDED
    if acl.is_null() {
        io::Error::last_os_error().raw_os_error() == Some(libc::ENOENT)
    } else {
        unsafe { acl_free(acl) };
        false
    }
}

fn stat(file: &File) -> io::Result<libc::stat> {
    let mut info = mem::MaybeUninit::uninit();
    check(unsafe { libc::fstat(file.as_raw_fd(), info.as_mut_ptr()) })?;
    Ok(unsafe { info.assume_init() })
}

fn owned(s: &libc::stat) -> bool {
    s.st_uid == unsafe { libc::geteuid() } && s.st_gid == unsafe { libc::getegid() }
}

fn directory(file: &File) -> Result<()> {
    let s = stat(file)?;
    ensure!(
        owned(&s) && s.st_mode & 0o022 == 0 && no_acl(file),
        "untrusted directory"
    );
    Ok(())
}

fn root(path: &Path) -> Result<File> {
    let name = CString::new(path.as_os_str().as_bytes())?;
    let file = open(libc::AT_FDCWD, &name, libc::O_DIRECTORY)?;
    directory(&file)?;
    let mut v = mem::MaybeUninit::<libc::statfs>::uninit();
    check(unsafe { libc::fstatfs(file.as_raw_fd(), v.as_mut_ptr()) })?;
    let v = unsafe { v.assume_init() };
    ensure!(
        unsafe { CStr::from_ptr(v.f_fstypename.as_ptr()) } == c"apfs"
            && v.f_flags & libc::MNT_IGNORE_OWNERSHIP as u32 == 0,
        "expected ownership-enabled APFS"
    );
    Ok(file)
}

fn names(row: &[u8]) -> Option<Vec<CString>> {
    let tab = row.iter().position(|b| *b == b'\t')?;
    let oid = row[..tab]
        .strip_prefix(b"100644 blob ")
        .or_else(|| row[..tab].strip_prefix(b"100755 blob "))?;
    if !super::hex(oid) {
        return None;
    }
    row[tab + 1..]
        .split(|b| *b == b'/')
        .map(|part| {
            if part.is_empty()
                || part == b"."
                || part == b".."
                || part.eq_ignore_ascii_case(b".git")
            {
                None
            } else {
                CString::new(part).ok()
            }
        })
        .collect()
}

fn parent(root: &File, names: &[CString], dev: libc::dev_t) -> Result<File> {
    let mut dir = root.try_clone()?;
    for name in names {
        dir = open(dir.as_raw_fd(), name, libc::O_DIRECTORY)?;
        directory(&dir)?;
        ensure!(stat(&dir)?.st_dev == dev, "mount point");
    }
    Ok(dir)
}

type Provenance = Option<Vec<u8>>;
const PROVENANCE: &CStr = c"com.apple.provenance";
const MAX_PROVENANCE_BYTES: usize = 256;

fn list_xattrs(fd: i32) -> Result<Option<()>> {
    // A bounded list accepts zero names or exactly the one literal, including its NUL.
    let mut names = [0u8; c"com.apple.provenance".to_bytes_with_nul().len()];
    let count = unsafe {
        libc::flistxattr(
            fd,
            names.as_mut_ptr().cast(),
            names.len(),
            libc::XATTR_SHOWCOMPRESSION,
        )
    };
    match count {
        0 => Ok(None),
        n if n as usize == names.len() && names == PROVENANCE.to_bytes_with_nul() => Ok(Some(())),
        _ => anyhow::bail!("unexpected or unreadable xattr list"),
    }
}

fn absent_xattr(fd: i32, name: &CStr) -> bool {
    let size = unsafe {
        libc::fgetxattr(
            fd,
            name.as_ptr(),
            ptr::null_mut(),
            0,
            0,
            libc::XATTR_SHOWCOMPRESSION,
        )
    };
    size == -1 && io::Error::last_os_error().raw_os_error() == Some(libc::ENOATTR)
}

fn provenance(file: &File) -> Result<Provenance> {
    let fd = file.as_raw_fd();
    let before = change_time(&stat(file)?);
    let listed = list_xattrs(fd)?;
    // Explicitly reject hidden compression metadata and forks even if the name list omits them.
    for name in [c"com.apple.decmpfs", c"com.apple.ResourceFork"] {
        ensure!(absent_xattr(fd, name), "hidden filesystem metadata");
    }
    let value = if listed.is_some() {
        let mut data = [0u8; MAX_PROVENANCE_BYTES];
        let len = unsafe {
            libc::fgetxattr(
                fd,
                PROVENANCE.as_ptr(),
                data.as_mut_ptr().cast(),
                data.len(),
                0,
                libc::XATTR_SHOWCOMPRESSION,
            )
        };
        ensure!(
            len >= 0 && (len as usize) <= data.len(),
            "unreadable provenance"
        );
        Some(data[..len as usize].to_vec())
    } else {
        ensure!(
            absent_xattr(fd, PROVENANCE),
            "unlisted or unreadable provenance"
        );
        None
    };
    ensure!(
        list_xattrs(fd)? == listed && change_time(&stat(file)?) == before,
        "xattrs changed during inspection"
    );
    Ok(value)
}

fn change_time(s: &libc::stat) -> (i64, i64) {
    (s.st_ctime, s.st_ctime_nsec)
}

// Reject devices, FIFOs and symlinks before opening; recheck the opened inode.
fn input(dir: &File, name: &CStr) -> Result<File> {
    let mut info = mem::MaybeUninit::uninit();
    check(unsafe {
        libc::fstatat(
            dir.as_raw_fd(),
            name.as_ptr(),
            info.as_mut_ptr(),
            libc::AT_SYMLINK_NOFOLLOW,
        )
    })?;
    let before = unsafe { info.assume_init() };
    ensure!(
        before.st_mode & libc::S_IFMT == libc::S_IFREG && owned(&before),
        "not an owned regular file"
    );
    let file = open(dir.as_raw_fd(), name, 0)?;
    let after = stat(&file)?;
    ensure!(
        (before.st_dev, before.st_ino) == (after.st_dev, after.st_ino),
        "path changed"
    );
    Ok(file)
}

fn plain(file: &File, s: &libc::stat, dev: libc::dev_t) -> bool {
    let fd = file.as_raw_fd();
    s.st_mode & libc::S_IFMT == libc::S_IFREG
        && s.st_dev == dev
        && owned(s)
        && s.st_nlink == 1
        && s.st_flags == 0
        && s.st_mode & 0o7022 == 0
        && (MIN_FILE..=MAX_FILE).contains(&(s.st_size as u64))
        && no_acl(file)
        && unsafe { libc::lseek(fd, 0, libc::SEEK_DATA) } == 0
        && unsafe { libc::lseek(fd, 0, libc::SEEK_HOLE) } == s.st_size
}

// Returned bitmap, length and packed data are checked before using attribute values.
fn request(mask: u32) -> libc::attrlist {
    libc::attrlist {
        bitmapcount: 5,
        reserved: 0,
        commonattr: mask,
        volattr: 0,
        dirattr: 0,
        fileattr: 0,
        forkattr: 0,
    }
}

fn attrs(file: &File, mask: u32) -> Result<Vec<u8>> {
    let mut req = request(mask | libc::ATTR_CMN_RETURNED_ATTRS);
    let mut out = [0u8; 160];
    check(unsafe {
        libc::fgetattrlist(
            file.as_raw_fd(),
            (&mut req as *mut libc::attrlist).cast(),
            out.as_mut_ptr().cast(),
            out.len(),
            0,
        )
    })?;
    let len = u32::from_ne_bytes(out[..4].try_into()?) as usize;
    ensure!((24..=out.len()).contains(&len), "invalid attribute length");
    let returned = u32::from_ne_bytes(out[4..8].try_into()?);
    if mask == OTHER {
        // APFS omits FinderInfo when absent. The empty xattr check independently
        // establishes its absence. Require affirmative encoding and protection data.
        let required = libc::ATTR_CMN_RETURNED_ATTRS
            | libc::ATTR_CMN_SCRIPT
            | libc::ATTR_CMN_DATA_PROTECT_FLAGS;
        ensure!(
            returned & required == required,
            "unreported APFS attributes"
        );
    }
    if mask == TIMES {
        ensure!(
            returned == req.commonattr && len == 24 + 5 * mem::size_of::<libc::timespec>(),
            "incomplete APFS times"
        );
    }
    Ok(out[4..len].to_vec())
}

fn set_times(file: &File, expected: &[u8]) -> Result<()> {
    let mut req = request(TIMES);
    let mut data = expected[20..].to_vec();
    check(unsafe {
        libc::fsetattrlist(
            file.as_raw_fd(),
            (&mut req as *mut libc::attrlist).cast(),
            data.as_mut_ptr().cast(),
            data.len(),
            0,
        )
    })?;
    ensure!(attrs(file, TIMES)? == expected, "timestamps differ");
    Ok(())
}

fn clone_into(source: &File, dir: &File, name: &CStr) -> Result<File> {
    // CLONE_NOOWNERCOPY | CLONE_ACL. Preserve a raced-in ACL for inspection.
    check(unsafe {
        libc::fclonefileat(source.as_raw_fd(), dir.as_raw_fd(), name.as_ptr(), 2 | 4)
    })?;
    Ok(open(dir.as_raw_fd(), name, 0)?)
}

fn equal(left: &File, right: &File, len: u64, until: Instant) -> Result<bool> {
    let mut a = [0u8; 32768];
    let mut b = [0u8; 32768];
    let mut offset = 0;
    while offset < len {
        if Instant::now() >= until {
            return Ok(false);
        }
        let n = (len - offset).min(a.len() as u64) as usize;
        left.read_exact_at(&mut a[..n], offset)?;
        right.read_exact_at(&mut b[..n], offset)?;
        if a[..n] != b[..n] {
            return Ok(false);
        }
        offset += n as u64;
    }
    Ok(true)
}

struct Staged {
    clone: File,
    original: File,
    donor: File,
    donor_ctime: (i64, i64),
    provenance: Provenance,
    parent: File,
    times: Vec<u8>,
    dir_times: Vec<u8>,
    mode: libc::mode_t,
    dev: libc::dev_t,
}

#[allow(clippy::too_many_arguments)]
fn prepare(
    source: &File,
    tree: &File,
    scratch: &File,
    path: &[CString],
    dev: libc::dev_t,
    remaining: &mut u64,
    until: Instant,
    after_clone: &impl Fn(&File),
    read_provenance: &impl Fn(&File) -> Result<Provenance>,
) -> Result<Staged> {
    let (name, components) = path.split_last().unwrap();
    let source_parent = parent(source, components, dev)?;
    let parent = parent(tree, components, dev)?;
    let original = input(&parent, name)?;
    let donor = input(&source_parent, name)?;
    let d = stat(&donor)?;
    let o = stat(&original)?;
    ensure!(
        d.st_size == o.st_size
            && d.st_ino != o.st_ino
            && plain(&donor, &d, dev)
            && plain(&original, &o, dev),
        "unsupported pair"
    );
    let expected_provenance = read_provenance(&original)?;
    ensure!(
        read_provenance(&donor)? == expected_provenance,
        "donor provenance differs"
    );
    let len = o.st_size as u64;
    ensure!(
        len <= *remaining && Instant::now() < until,
        "budget exhausted"
    );
    *remaining -= len;
    let clone = clone_into(&donor, scratch, c"candidate")?;
    after_clone(&clone);
    let c = stat(&clone)?;
    let after = stat(&donor)?;
    ensure!(
        change_time(&d) == change_time(&after)
            && plain(&donor, &after, dev)
            && plain(&clone, &c, dev)
            && read_provenance(&donor)? == expected_provenance
            && read_provenance(&clone)? == expected_provenance
            && c.st_ino != d.st_ino
            && c.st_ino != o.st_ino
            && c.st_size == o.st_size,
        "unstable donor"
    );
    // Reading an oracle clone preserves Git's atime even on a mismatch.
    let reference = clone_into(&original, scratch, c"reference")?;
    ensure!(
        equal(&clone, &reference, len, until)?,
        "bytes differ or deadline reached"
    );
    ensure!(
        attrs(&clone, OTHER)? == attrs(&original, OTHER)?,
        "other APFS attributes differ"
    );
    let times = attrs(&original, TIMES)?;
    check(unsafe { libc::fchmod(clone.as_raw_fd(), o.st_mode & 0o777) })?;
    set_times(&clone, &times)?;
    let c = stat(&clone)?;
    ensure!(
        plain(&clone, &c, dev)
            && c.st_mode == o.st_mode
            && read_provenance(&clone)? == expected_provenance,
        "clone metadata differs"
    );
    let dir_times = attrs(&parent, TIMES)?;
    Ok(Staged {
        clone,
        original,
        donor,
        donor_ctime: change_time(&d),
        provenance: expected_provenance,
        parent,
        times,
        dir_times,
        mode: o.st_mode,
        dev,
    })
}

fn swap(scratch: &File, dest: &File, name: &CStr) -> io::Result<()> {
    check(unsafe {
        libc::renameatx_np(
            scratch.as_raw_fd(),
            c"candidate".as_ptr(),
            dest.as_raw_fd(),
            name.as_ptr(),
            libc::RENAME_SWAP,
        )
    })
}

fn install(
    staged: Staged,
    scratch: &File,
    name: &CStr,
    read_provenance: &impl Fn(&File) -> Result<Provenance>,
) -> Result<bool> {
    if swap(scratch, &staged.parent, name).is_err() {
        return Ok(false);
    }
    // Cross-directory swap can reset date-added. Verify the installed inode in
    // its final private location while the original is still available to swap back.
    let validate = || -> Result<()> {
        let installed = open(staged.parent.as_raw_fd(), name, 0)?;
        ensure!(
            installed.metadata()?.ino() == staged.clone.metadata()?.ino(),
            "different inode"
        );
        if attrs(&installed, TIMES)? != staged.times {
            set_times(&installed, &staged.times)?;
        }
        let s = stat(&installed)?;
        ensure!(
            plain(&installed, &s, staged.dev)
                && s.st_mode == staged.mode
                && read_provenance(&installed)? == staged.provenance
                && read_provenance(&staged.original)? == staged.provenance
                && read_provenance(&staged.donor)? == staged.provenance
                && change_time(&stat(&staged.donor)?) == staged.donor_ctime
                && attrs(&installed, OTHER)? == attrs(&staged.original, OTHER)?,
            "postcondition"
        );
        set_times(&staged.parent, &staged.dir_times)
    };
    if validate().is_ok() {
        return Ok(true);
    }
    swap(scratch, &staged.parent, name)?;
    set_times(&staged.parent, &staged.dir_times)?;
    // Never publish the bundle if even rollback left metadata uncertain.
    if attrs(&staged.original, TIMES)? != staged.times {
        set_times(&staged.original, &staged.times)?;
    }
    ensure!(
        read_provenance(&staged.original)? == staged.provenance,
        "oracle xattrs changed"
    );
    Ok(false)
}

pub(super) fn share(repo: &Path, oracle: &Path, workspace: &Path, rows: &[u8]) -> Result<()> {
    let (Ok(source), Ok(tree), Ok(scratch)) = (root(repo), root(oracle), root(workspace)) else {
        return Ok(());
    };
    let dev = stat(&tree)?.st_dev;
    if stat(&source)?.st_dev != dev || stat(&scratch)?.st_dev != dev {
        return Ok(());
    }
    let until = Instant::now() + TIME;
    let mut remaining = MAX_BYTES;
    for path in rows
        .split(|b| *b == 0)
        .take(MAX_ROWS)
        .filter_map(names)
        .take(MAX_FILES)
    {
        if Instant::now() >= until || remaining < MIN_FILE {
            break;
        }
        if let Ok(staged) = prepare(
            &source,
            &tree,
            &scratch,
            &path,
            dev,
            &mut remaining,
            until,
            &|_| {},
            &provenance,
        ) {
            install(staged, &scratch, path.last().unwrap(), &provenance)?;
        }
        clear_clones(&scratch)?;
    }
    Ok(())
}

// The workspace is owner-only and lives inside a marked warm attempt.
pub(super) fn clear_workspace(path: &Path) -> Result<()> {
    let name = CString::new(path.as_os_str().as_bytes())?;
    let workspace = open(libc::AT_FDCWD, &name, libc::O_DIRECTORY)?;
    clear_clones(&workspace)
}

fn clear_clones(scratch: &File) -> Result<()> {
    for name in [c"candidate", c"reference"] {
        let remove = || check(unsafe { libc::unlinkat(scratch.as_raw_fd(), name.as_ptr(), 0) });
        match remove() {
            Ok(()) => continue,
            Err(error) if error.raw_os_error() == Some(libc::ENOENT) => continue,
            Err(error) if error.raw_os_error() == Some(libc::EPERM) => {}
            Err(error) => return Err(error.into()),
        }
        // Only a fresh single-link COW inode may be unflagged.
        let file = input(scratch, name)?;
        let s = stat(&file)?;
        ensure!(owned(&s) && s.st_nlink == 1, "unexpected scratch inode");
        check(unsafe { libc::fchflags(file.as_raw_fd(), s.st_flags & !libc::UF_IMMUTABLE) })?;
        remove()?;
    }
    Ok(())
}

#[cfg(test)]
#[path = "apfs_donor_tests.rs"]
mod tests;
