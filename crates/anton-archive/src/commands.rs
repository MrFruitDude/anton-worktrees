use super::check_cache::CheckCache;
use super::{pack_files, Archive, InputFile, Inventory, Tree, MAX_FILE, MAX_FILES};
use anyhow::{bail, ensure, Context, Result};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::ffi::OsString;
use std::fs::{self, File};
use std::io::{self, Write};
use std::path::Path;

const HELP: &str = "anton-archive create NEW_ARCHIVE DIR [DIR ...]
anton-archive create-indexed INVENTORY NEW_ARCHIVE
anton-archive list ARCHIVE
anton-archive check ARCHIVE [--cache]
anton-archive extract ARCHIVE ENTRY NEW_FILE

Create captures regular-file contents from idle directories in argument order.
Entries start at tree-00/, tree-01/, etc. List prints their names, sizes and SHA-256.
Check --cache can reuse decoded blocks within a 24 MiB cache budget.
Extract verifies the contents before creating a private file at the chosen path.
Use a filesystem backup to preserve permissions, links and other metadata.";

pub(super) fn run(args: &[OsString]) -> Result<()> {
    let name = args.first().and_then(|arg| arg.to_str());
    match (name, args.len()) {
        (Some("--help" | "-h"), 1) | (None, 0) => {
            writeln!(io::stdout().lock(), "{HELP}").map_err(Into::into)
        }
        (Some("--version" | "-V"), 1) => writeln!(
            io::stdout().lock(),
            "anton-archive {}",
            env!("CARGO_PKG_VERSION")
        )
        .map_err(Into::into),
        (Some("create"), n) if n >= 3 => create(Path::new(&args[1]), &args[2..]),
        (Some("create-indexed"), 3) => pack_files(
            super::inventory(Path::new(&args[1]))?,
            Path::new(&args[2]),
            114688,
        ),
        (Some("list"), 2) => list(Path::new(&args[1])),
        (Some("check"), 2) if args[1] != "--cache" => check(Path::new(&args[1]), false),
        (Some("check"), 3) if args[1] != "--cache" && args[2] == "--cache" => {
            check(Path::new(&args[1]), true)
        }
        (Some("extract"), 4) => extract(Path::new(&args[1]), &args[2], Path::new(&args[3])),
        _ => bail!("unknown command or incorrect arguments. Run anton-archive --help"),
    }
}

fn create(dest: &Path, roots: &[OsString]) -> Result<()> {
    ensure!(roots.len() <= MAX_FILES, "too many input directories");
    let mut groups = Vec::with_capacity(roots.len());
    let mut total = 0;
    for root in roots {
        let root = Path::new(root);
        ensure!(
            fs::symlink_metadata(root)?.is_dir(),
            "expected an input directory: {}",
            root.display()
        );
        let mut files = BTreeMap::new();
        let mut pending = vec![root.to_owned()];
        while let Some(dir) = pending.pop() {
            for result in fs::read_dir(&dir)? {
                let entry = result?;
                let path = entry.path();
                let relative = path.strip_prefix(root)?;
                ensure!(
                    relative.to_str().is_some() && relative.as_os_str().len() <= 4096,
                    "unsupported entry name"
                );
                let meta = fs::symlink_metadata(&path)?;
                if meta.is_dir() {
                    pending.push(path);
                    continue;
                }
                ensure!(
                    meta.is_file(),
                    "expected a regular file: {}",
                    path.display()
                );
                ensure!(
                    meta.len() <= MAX_FILE as u64,
                    "file too large: {}",
                    path.display()
                );
                total += 1;
                ensure!(total <= MAX_FILES, "file count exceeds {MAX_FILES}");
                files.insert(
                    relative.to_owned(),
                    InputFile {
                        bytes: meta.len() as usize,
                        sha256: None,
                    },
                );
            }
        }
        groups.push(Tree {
            root: root.to_owned(),
            files,
        });
    }
    ensure!(total != 0, "no regular files found");
    // Directory inputs are hashed as they are read. Training a global dictionary
    // would require another visit to source data, so this mode uses block donors.
    pack_files(Inventory { groups }, dest, 0)
}

// Open through pinned directories so a renamed parent cannot redirect a capture
// through a symlink. The explicit root itself also must be a real directory.
pub(super) fn input_at(root: &Path, relative: &Path) -> Result<File> {
    use rustix::fs::{open, openat, Mode, OFlags};
    let dir_flags = OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
    let mut directory = open(root, dir_flags, Mode::empty())?;
    let mut parts = relative.components().peekable();
    while let Some(component) = parts.next() {
        let std::path::Component::Normal(name) = component else {
            bail!("invalid input path")
        };
        if parts.peek().is_some() {
            directory = openat(&directory, name, dir_flags, Mode::empty())?;
            continue;
        }
        let flags = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
        #[cfg(target_os = "linux")]
        let opened = match openat(&directory, name, flags | OFlags::NOATIME, Mode::empty()) {
            Err(rustix::io::Errno::PERM) => openat(&directory, name, flags, Mode::empty()),
            value => value,
        };
        #[cfg(not(target_os = "linux"))]
        let opened = openat(&directory, name, flags, Mode::empty());
        let file = File::from(opened?);
        ensure!(file.metadata()?.is_file(), "expected a regular file");
        return Ok(file);
    }
    bail!("empty input path")
}

pub(super) fn read_input(root: &Path, relative: &Path, bytes: usize) -> Result<Vec<u8>> {
    use std::io::Read;
    use std::os::unix::fs::MetadataExt;
    let file = input_at(root, relative)?;
    let identity = |m: fs::Metadata| {
        (
            m.len(),
            m.ctime(),
            m.ctime_nsec(),
            m.mtime(),
            m.mtime_nsec(),
        )
    };
    let before = identity(file.metadata()?);
    ensure!(before.0 == bytes as u64, "file size changed during capture");
    let mut data = Vec::with_capacity(bytes);
    (&file).take(bytes as u64 + 1).read_to_end(&mut data)?;
    ensure!(
        identity(file.metadata()?) == before && data.len() == bytes,
        "file changed during capture"
    );
    Ok(data)
}

fn list(path: &Path) -> Result<()> {
    let archive = Archive::open(path)?;
    let mut output = io::stdout().lock();
    for item in archive.index.items {
        serde_json::to_writer(
            &mut output,
            &json!({"path": item.path, "bytes": item.bytes, "sha256": item.sha256}),
        )?;
        writeln!(output)?;
    }
    Ok(())
}

fn decode<B: AsRef<[u8]>>(
    archive: &mut Archive,
    recipe: usize,
    mut out: impl Write,
    mut read_block: impl FnMut(&mut Archive, u32) -> Result<B>,
) -> Result<String> {
    let mut hash = Sha256::new();
    for pos in 0..archive.index.recipes[recipe].len() {
        let block = archive.index.recipes[recipe][pos];
        let bytes = read_block(archive, block)?;
        hash.update(bytes.as_ref());
        out.write_all(bytes.as_ref())?;
    }
    Ok(format!("{:x}", hash.finalize()))
}

fn decode_for_check(
    archive: &mut Archive,
    cache: Option<&mut CheckCache>,
    recipe: usize,
) -> Result<String> {
    let Some(cache) = cache else {
        return decode(archive, recipe, io::sink(), Archive::plain);
    };
    decode(archive, recipe, io::sink(), |archive, block| {
        cache.decode(archive, block)
    })
}

fn check(path: &Path, use_cache: bool) -> Result<()> {
    let mut archive = Archive::open(path)?;
    let mut cache = if use_cache {
        CheckCache::plan(&archive.index)
    } else {
        None
    };
    let mut checked = BTreeMap::new();
    for idx in 0..archive.index.items.len() {
        let recipe = archive.index.items[idx].recipe;
        let result =
            match checked.entry(recipe) {
                std::collections::btree_map::Entry::Occupied(entry) => entry.into_mut(),
                std::collections::btree_map::Entry::Vacant(entry) => entry.insert(
                    decode_for_check(&mut archive, cache.as_mut(), recipe as usize)?,
                ),
            };
        let item = &archive.index.items[idx];
        ensure!(
            *result == item.sha256,
            "checksum mismatch for {}",
            item.path
        );
    }
    writeln!(
        io::stdout().lock(),
        "{}",
        json!({"files_verified":archive.index.items.len(),"recipes_verified":checked.len()})
    )?;
    Ok(())
}

fn extract(path: &Path, name: &std::ffi::OsStr, dest: &Path) -> Result<()> {
    let name = name.to_str().context("entry name must be UTF-8")?;
    let mut archive = Archive::open(path)?;
    let mut matches = archive.index.items.iter().filter(|item| item.path == name);
    let item = matches.next().context("entry missing from archive")?;
    ensure!(matches.next().is_none(), "ambiguous entry name");
    let recipe = item.recipe;
    let expected = item.sha256.clone();
    let staging = super::publish::PendingFile::new(dest)?;
    ensure!(
        decode(
            &mut archive,
            recipe as usize,
            staging.file(),
            Archive::plain
        )? == expected,
        "checksum mismatch for {name}"
    );
    staging.publish()
}
