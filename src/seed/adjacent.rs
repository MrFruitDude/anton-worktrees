//! Build a new APFS seed in unpublished staging using one compatible sealed seed.
mod pages;

use super::*;
use std::collections::HashMap;
use std::ffi::CString;
use std::io::Read;
use std::os::macos::fs::MetadataExt as MacMetadataExt;

pub(super) const LAST: &str = "last-built-commit";

pub(super) fn remember(dir: &Path, commit: &str) -> Result<()> {
    let temp = dir.join(".last-built-next");
    if !absent(&temp) {
        fs::remove_file(&temp)?;
    }
    let mut f = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&temp)?;
    f.write_all(commit.as_bytes())?;
    fs::rename(temp, dir.join(LAST))?;
    Ok(())
}

pub(super) fn forget(dir: &Path) -> Result<()> {
    for path in [dir.join(LAST), dir.join(".last-built-next")] {
        if !absent(&path) {
            fs::remove_file(path)?;
        }
    }
    Ok(())
}

pub(super) fn candidate(
    git: &Path,
    repo: &Path,
    dir: &Path,
    new: &Checkout,
    mode: u32,
    attrs: &mut Option<[PathBuf; 2]>,
) -> Result<Checkout> {
    ensure!(new.plain_checkout, "checkout transformations");
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(dir.join(LAST))?;
    let info = file.metadata()?;
    ensure!(
        info.is_file() && info.uid() == unsafe { libc::getuid() } && info.mode() & 0o077 == 0,
        "unsafe donor hint"
    );
    let mut oid = String::new();
    file.take(65).read_to_string(&mut oid)?;
    ensure!(hex(oid.as_bytes()), "invalid donor hint");
    let donor = inspect(git, repo, &oid, mode, attrs, None)?;
    ensure!(
        donor.commit == oid
            && donor.common == new.common
            && donor.key != new.key
            && donor.plain_checkout,
        "incompatible donor"
    );
    Ok(donor)
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Directory,
    File,
    Executable,
    Symlink,
}

type Manifest<'a> = HashMap<&'a str, Kind>;

// Git paths are bytes, whereas APFS can conflate distinct Unicode and case
// spellings. Only use a conservative ASCII subset, checking directory names
// as well as leaves across both revisions.
fn manifest<'a>(tree: &'a [u8], spellings: &mut HashMap<String, &'a str>) -> Result<Manifest<'a>> {
    let mut paths = HashMap::new();
    for row in tree.split(|b| *b == 0).filter(|r| !r.is_empty()) {
        let (meta, path) = std::str::from_utf8(row)?
            .split_once('\t')
            .context("invalid tree")?;
        let (mode, oid) = meta.split_once(" blob ").context("unsupported entry")?;
        ensure!(hex(oid.as_bytes()), "invalid blob id");
        let kind = match mode {
            "100644" => Kind::File,
            "100755" => Kind::Executable,
            "120000" => Kind::Symlink,
            _ => anyhow::bail!("unsupported mode"),
        };
        let mut end = 0;
        for name in path.split('/') {
            ensure!(
                !name.is_empty()
                    && !name.ends_with(['.', ' '])
                    && !name.eq_ignore_ascii_case(".git")
                    && !name.eq_ignore_ascii_case(".gitattributes")
                    && name
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b"._- ".contains(&b)),
                "ambiguous path or tree attributes"
            );
            end += name.len();
            let prefix = &path[..end];
            ensure!(
                *spellings
                    .entry(prefix.to_ascii_lowercase())
                    .or_insert(prefix)
                    == prefix,
                "case alias"
            );
            let leaf = end == path.len();
            let prev = paths.insert(prefix, if leaf { kind } else { Kind::Directory });
            ensure!(
                prev.is_none() || (!leaf && prev == Some(Kind::Directory)),
                "path conflict"
            );
            end += 1;
        }
    }
    Ok(paths)
}

// Some macOS processes receive an OS provenance attribute on every new
// inode. Accept only this single attribute, and only when its bytes match
// the freshly created counterpart of the same type in this warm.
fn provenance(path: &Path) -> Result<Vec<u8>> {
    native::no_acl(path)?;
    let path = CString::new(path.as_os_str().as_bytes())?;
    let key = c"com.apple.provenance";
    let mut names = [0u8; 64];
    let n = unsafe {
        libc::listxattr(
            path.as_ptr(),
            names.as_mut_ptr().cast(),
            names.len(),
            libc::XATTR_NOFOLLOW,
        )
    };
    if n == 0 {
        return Ok(Vec::new());
    }
    ensure!(
        n >= 0 && names.get(..n as usize) == Some(key.to_bytes_with_nul()),
        "unsupported extended attributes"
    );
    let mut value = [0u8; 64];
    let n = unsafe {
        libc::getxattr(
            path.as_ptr(),
            key.as_ptr(),
            value.as_mut_ptr().cast(),
            value.len(),
            0,
            libc::XATTR_NOFOLLOW,
        )
    };
    ensure!(n > 0, "unknown provenance");
    Ok(value[..n as usize].to_owned())
}

struct Provenance {
    dir: Vec<u8>,
    file: Vec<u8>,
    link: Vec<u8>,
}

// Compare every entry of the private clone against the old tree, including
// empty/ignored directories and Git-irrelevant metadata. Never follow a link.
fn verify_entries(
    root: &Path,
    mut expected: Manifest<'_>,
    mode: u32,
    gid: u32,
    attrs: &Provenance,
) -> Result<()> {
    let mut todo = vec![(root.to_owned(), Kind::Directory)];
    while let Some((path, kind)) = todo.pop() {
        let m = path.symlink_metadata()?;
        let (right_type, perm) = match kind {
            Kind::Directory => (m.is_dir(), mode),
            Kind::Symlink => (m.is_symlink(), mode),
            Kind::File => (m.is_file(), mode & 0o666),
            Kind::Executable => (m.is_file(), mode),
        };
        ensure!(
            right_type
                && m.mode() & 0o7777 == perm
                && m.st_flags() == 0
                && m.uid() == unsafe { libc::getuid() }
                && m.gid() == gid
                && (m.is_dir() || m.nlink() == 1),
            "unexpected clone metadata"
        );
        let reference = match kind {
            Kind::Directory => &attrs.dir,
            Kind::Symlink => &attrs.link,
            _ => &attrs.file,
        };
        ensure!(
            &provenance(&path)? == reference,
            "different donor provenance"
        );
        if m.is_dir() {
            for child in fs::read_dir(&path)? {
                let child = child?.path();
                let name = child
                    .strip_prefix(root)?
                    .to_str()
                    .context("unexpected donor path")?;
                let kind = expected.remove(name).context("extra donor entry")?;
                todo.push((child, kind));
            }
        }
    }
    ensure!(expected.is_empty(), "missing donor entry");
    Ok(())
}

pub(super) fn materialize(
    git: &Path,
    repo: &Path,
    building: &Path,
    new: &Checkout,
    donor: &Checkout,
    mode: u32,
    tree: &[u8],
) -> Result<()> {
    let bucket = building.parent().context("missing bucket")?;
    let bundle = bucket.join(&donor.key);
    let (index, entries) = read_index(&bundle)?;
    let old_tree = checked(private_git(git, repo).args(["ls-tree", "-rz", &donor.tree]))?;
    let mut spellings = HashMap::new();
    let old = manifest(&old_tree, &mut spellings)?;
    manifest(tree, &mut spellings)?;
    let root = building.join("tree");
    native::clone(&bundle.join("tree"), &root, entries)?;

    let movement = building.join("movement");
    let git_move = || worktree_git(git, repo, &root, &movement);
    checked(git_move().args(["read-tree", &donor.tree]))?;
    ensure!(
        fs::read(&movement)? == index,
        "donor index differs from Git"
    );
    let link = building.join("link-probe");
    std::os::unix::fs::symlink("missing", &link)?;
    let attrs = Provenance {
        dir: provenance(building)?,
        file: provenance(&movement)?,
        link: provenance(&link)?,
    };
    fs::remove_file(link)?;
    verify_entries(&root, old, mode, building.metadata()?.gid(), &attrs)?;
    // Fresh read-tree entries have zero stat data. Git checks the blob bytes
    // before recording any stat data, including for same-length dirty files.
    checked(git_move().args(["update-index", "--really-refresh"]))?;
    let pages = pages::reserve(&old_tree, tree, &root, building)?;
    checked(git_move().args(["read-tree", "--reset", "-u", &donor.tree, &new.tree]))?;
    pages::finish(pages)?;
    fs::remove_file(movement)?;
    checked(
        worktree_git(git, repo, &root, &building.join("index")).args(["read-tree", &new.tree]),
    )?;
    Ok(())
}
