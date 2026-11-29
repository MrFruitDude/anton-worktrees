//! Private filesystem seeds for Git worktrees. A miss is safe to replay only
//! before registration, or after Git has removed the temporary registration.

#[cfg(target_os = "macos")]
mod apfs_donor;
#[cfg(target_os = "linux")]
mod donor;
mod native;

use anyhow::{ensure, Context, Result};
use sha2::{Digest, Sha256};
use std::{
    ffi::OsStr,
    fs::{self, DirBuilder, File, OpenOptions},
    io::{self, Read, Write},
    os::{
        fd::AsRawFd,
        unix::{
            ffi::OsStrExt,
            fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt},
        },
    },
    path::{Path, PathBuf},
    process::{Command, Output, Stdio},
};
use tempfile::TempDir;

#[derive(Debug, PartialEq, Eq)]
struct Checkout {
    common: PathBuf,
    commit: String,
    tree: String,
    key: String,
}

fn absent(path: &Path) -> bool {
    matches!(path.symlink_metadata(), Err(error) if error.kind() == io::ErrorKind::NotFound)
}

fn absolute(bytes: &[u8]) -> Result<PathBuf> {
    let path = Path::new(OsStr::from_bytes(bytes));
    ensure!(
        path.is_absolute() && !bytes.contains(&0),
        "unexpected Git path"
    );
    Ok(path.to_owned())
}

fn git_command(git: &Path, repo: &Path) -> Command {
    let mut command = Command::new(git);
    command.arg("-C").arg(repo).env("GIT_NO_LAZY_FETCH", "1");
    command
}

fn private_git(git: &Path, repo: &Path) -> Command {
    let mut command = git_command(git, repo);
    command.args([
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "hook.post-checkout.enabled=false",
        "-c",
        "hook.post-index-change.enabled=false",
        "-c",
        "hook.reference-transaction.enabled=false",
    ]);
    command
}

fn checked(command: &mut Command) -> Result<Vec<u8>> {
    let Output {
        status,
        stdout,
        stderr,
    } = command.output()?;
    ensure!(
        status.success() && stderr.is_empty(),
        "Git command failed: {}",
        String::from_utf8_lossy(&stderr)
    );
    Ok(stdout)
}

fn hex(bytes: &[u8]) -> bool {
    matches!(bytes.len(), 40 | 64)
        && bytes
            .iter()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
}

fn digest(data: &[u8]) -> String {
    format!("{:x}", Sha256::digest(data))
}

pub fn supported_environment() -> bool {
    let count = std::env::var("GIT_CONFIG_COUNT").unwrap_or_else(|_| "0".into());
    if count.len() != 1 || !count.as_bytes()[0].is_ascii_digit() {
        return false;
    }
    let mut overrides = Vec::new();
    for i in 0..count.as_bytes()[0] - b'0' {
        let key = format!("GIT_CONFIG_KEY_{i}");
        let value = format!("GIT_CONFIG_VALUE_{i}");
        let expected = match std::env::var(&key)
            .unwrap_or_default()
            .to_ascii_lowercase()
            .as_str()
        {
            "safe.barerepository" => "explicit",
            "maintenance.auto" => "false",
            "gc.auto" => "0",
            _ => return false,
        };
        if std::env::var(&value).as_deref() != Ok(expected) {
            return false;
        }
        overrides.extend([key, value]);
    }
    std::env::vars_os().all(|(key, _)| {
        let key = key.as_os_str().as_bytes();
        !key.starts_with(b"GIT_")
            || matches!(
                key,
                b"GIT_OPTIONAL_LOCKS"
                    | b"GIT_TERMINAL_PROMPT"
                    | b"GIT_PAGER"
                    | b"GIT_PROGRESS_DELAY"
                    | b"GIT_CONFIG_COUNT"
                    | b"GIT_CONFIG_NOSYSTEM"
                    | b"GIT_CONFIG_GLOBAL"
                    | b"GIT_CONFIG_SYSTEM"
                    | b"GIT_AUTHOR_NAME"
                    | b"GIT_AUTHOR_EMAIL"
                    | b"GIT_AUTHOR_DATE"
                    | b"GIT_COMMITTER_NAME"
                    | b"GIT_COMMITTER_EMAIL"
                    | b"GIT_COMMITTER_DATE"
            )
            || overrides.iter().any(|item| item.as_bytes() == key)
    })
}

fn has_packed_replacement(common: &Path) -> io::Result<bool> {
    const PATTERN: &[u8] = b" refs/replace/";
    let path = common.join("packed-refs");
    if absent(&path) {
        return Ok(false);
    }
    let mut file = File::open(path)?;
    let finder = memchr::memmem::Finder::new(PATTERN);
    let mut buffer = [0u8; 64 * 1024];
    let mut retained = 0;
    loop {
        let count = file.read(&mut buffer[retained..])?;
        if count == 0 {
            return Ok(false);
        }
        let end = retained + count;
        if finder.find(&buffer[..end]).is_some() {
            return Ok(true);
        }
        // A replacement ref name may cross the boundary of two reads.
        retained = (PATTERN.len() - 1).min(end);
        buffer.copy_within(end - retained..end, 0);
    }
}

fn attribute_paths(git: &Path, repo: &Path) -> Result<[PathBuf; 2]> {
    ensure!(supported_environment(), "unsupported Git environment");
    let vars = checked(git_command(git, repo).args(["var", "-l"]))?;
    let read_path = |key: &[u8]| {
        let mut matches = vars
            .split(|b| *b == b'\n')
            .filter_map(|row| row.strip_prefix(key));
        let path = matches.next().context("unknown attributes path")?;
        ensure!(matches.next().is_none(), "ambiguous attributes path");
        absolute(path)
    };
    Ok([
        read_path(b"GIT_ATTR_SYSTEM=")?,
        read_path(b"GIT_ATTR_GLOBAL=")?,
    ])
}

fn inspect(
    git: &Path,
    repo: &Path,
    reference: &str,
    mode: u32,
    attributes: &mut Option<[PathBuf; 2]>,
    branch: Option<&str>,
) -> Result<Checkout> {
    ensure!(
        reference
            .as_bytes()
            .first()
            .is_some_and(|b| b.is_ascii_alphanumeric() || *b == b'_')
            && reference
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_./-".contains(&b)),
        "unsupported ref"
    );
    let revision = format!("{reference}^{{commit}}");
    let tree = format!("{reference}^{{tree}}");
    let mut paths_query = vec![
        "rev-parse",
        "--path-format=absolute",
        "--git-common-dir",
        "--git-path",
        "hooks",
        "--git-path",
        "info/attributes",
        &revision,
        &tree,
    ];
    if branch.is_some() {
        paths_query.extend(["--symbolic-full-name", reference]);
    }
    let queries: [&[&str]; 2] = [&paths_query, &["config", "--null", "--list"]];
    // Start both read-only Git queries before waiting, and reap both children.
    let children = queries.map(|args| {
        git_command(git, repo)
            .args(args)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
    });
    // Discover external attribute paths on the first inspection only. Both
    // children must still be reaped if attribute discovery fails.
    let attr_result = match attributes {
        None => attribute_paths(git, repo).map(|value| *attributes = Some(value)),
        Some(_) => Ok(()),
    };
    let [paths, config] = children.map(|child| -> Result<Vec<u8>> {
        let output = child?.wait_with_output()?;
        ensure!(
            output.status.success() && output.stderr.is_empty(),
            "Git checkout query failed"
        );
        Ok(output.stdout)
    });
    attr_result?;
    let (paths, config) = (paths?, config?);
    let rows: Vec<_> = paths
        .strip_suffix(b"\n")
        .unwrap_or(&paths)
        .split(|b| *b == b'\n')
        .collect();
    ensure!(
        rows.len() == 5 + usize::from(branch.is_some()) && hex(rows[3]) && hex(rows[4]),
        "ambiguous ref or path"
    );
    if let Some(branch) = branch {
        ensure!(rows[5] == branch.as_bytes(), "ambiguous branch");
    }
    let common = absolute(rows[0])?.canonicalize()?;
    let hooks = absolute(rows[1])?;
    let metadata = common.metadata()?;
    ensure!(
        metadata.uid() == unsafe { libc::getuid() },
        "unowned Git directory"
    );
    for hook in [
        "post-checkout",
        "post-index-change",
        "reference-transaction",
    ] {
        ensure!(absent(&hooks.join(hook)), "Git hook present");
    }
    for relative in ["refs/replace", "info/grafts", "config.worktree", "shallow"] {
        ensure!(absent(&common.join(relative)), "unsupported Git metadata");
    }
    ensure!(!has_packed_replacement(&common)?, "packed replacements");
    ensure!(absent(&absolute(rows[2])?), "local attributes");
    // core.attributesFile overrides are rejected below. With the same Git
    // executable and process environment, the default paths stay the same.
    // Check for newly created files again immediately before publication.
    for path in attributes.as_ref().context("unknown attributes")? {
        ensure!(absent(path), "external attributes");
    }

    let executable = if git.components().count() > 1 || git.is_absolute() {
        git.canonicalize()?
    } else {
        std::env::split_paths(&std::env::var_os("PATH").context("missing PATH")?)
            .map(|dir| dir.join(git))
            .find(|path| {
                path.metadata()
                    .is_ok_and(|m| m.is_file() && m.mode() & 0o111 != 0)
            })
            .context("Git executable missing")?
            .canonicalize()?
    };
    let bin = executable.metadata()?;
    let mut identity = Sha256::new();
    for item in [
        b"strata-rust-seed-v1".as_slice(),
        common.as_os_str().as_bytes(),
        format!("{}:{}", metadata.dev(), metadata.ino()).as_bytes(),
        rows[4],
        mode.to_string().as_bytes(),
        executable.as_os_str().as_bytes(),
        format!(
            "{}:{}:{}:{}",
            bin.dev(),
            bin.ino(),
            bin.mtime(),
            bin.mtime_nsec()
        )
        .as_bytes(),
    ] {
        identity.update(b"\0");
        identity.update(item);
    }
    for record in config.split(|b| *b == 0).filter(|row| !row.is_empty()) {
        let mut fields = record.split(|b| *b == b'\n');
        let key = fields.next().unwrap_or_default();
        let _value = fields.next();
        ensure!(fields.next().is_none(), "multiline Git configuration");
        ensure!(
            ![b"hook.".as_slice(), b"includeif.", b"filter.", b"remote."]
                .iter()
                .any(|prefix| key.starts_with(prefix)
                    && (*prefix != b"remote." || key.ends_with(b".promisor"))),
            "checkout-dependent config"
        );
        if [
            b"core.".as_slice(),
            b"extensions.",
            b"index.",
            b"worktree.",
            b"checkout.",
            b"submodule.",
        ]
        .iter()
        .any(|prefix| key.starts_with(prefix))
        {
            if matches!(
                key,
                b"checkout.workers" | b"checkout.thresholdforparallelism"
            ) {
                continue;
            }
            ensure!(
                matches!(
                    key,
                    b"core.repositoryformatversion"
                        | b"core.filemode"
                        | b"core.bare"
                        | b"core.logallrefupdates"
                        | b"core.ignorecase"
                        | b"core.precomposeunicode"
                        | b"core.symlinks"
                        | b"core.autocrlf"
                        | b"core.eol"
                        | b"core.safecrlf"
                        | b"core.sharedrepository"
                        | b"core.protecthfs"
                        | b"core.protectntfs"
                        | b"extensions.objectformat"
                ),
                "unsupported checkout configuration"
            );
            ensure!(
                key != b"core.sharedrepository",
                "shared repository permissions"
            );
            identity.update(record);
            identity.update(b"\0");
        }
    }
    Ok(Checkout {
        common,
        commit: String::from_utf8(rows[3].to_owned())?,
        tree: String::from_utf8(rows[4].to_owned())?,
        key: format!("{:x}", identity.finalize()),
    })
}

fn private(path: &Path) -> Result<()> {
    let metadata = path.symlink_metadata()?;
    ensure!(
        metadata.is_dir()
            && metadata.uid() == unsafe { libc::getuid() }
            && metadata.mode() & 0o077 == 0,
        "storage is not owner-only"
    );
    native::no_acl(path)
}

fn cache_directory(cache: &Path, common: &Path, create: bool) -> Result<PathBuf> {
    let version = cache.join("rust-v1");
    let directory = version.join(digest(common.as_os_str().as_bytes()));
    for path in [cache, &version, &directory] {
        if create && absent(path) {
            let created = DirBuilder::new()
                .mode(0o700)
                .recursive(path == cache)
                .create(path);
            if let Err(error) = created {
                ensure!(error.kind() == io::ErrorKind::AlreadyExists, "{error}");
            }
        }
        private(path)?;
    }
    Ok(directory)
}

fn lock(directory: &Path, operation: libc::c_int) -> Result<File> {
    let file = OpenOptions::new()
        .write(true)
        .create(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(directory.join("lock"))?;
    let info = file.metadata()?;
    ensure!(
        info.is_file() && info.uid() == unsafe { libc::getuid() } && info.mode() & 0o077 == 0,
        "unsafe cache lock"
    );
    ensure!(
        unsafe { libc::flock(file.as_raw_fd(), operation | libc::LOCK_NB) } == 0,
        "cache busy"
    );
    Ok(file)
}

fn read_index(bundle: &Path) -> Result<(Vec<u8>, u32)> {
    private(bundle)?;
    let path = bundle.join("index");
    let info = path.symlink_metadata()?;
    ensure!(
        info.is_file() && info.uid() == unsafe { libc::getuid() } && info.mode() & 0o777 == 0o400,
        "unsealed index"
    );
    let bytes = fs::read(path)?;
    ensure!(
        bytes.len() >= 12
            && bytes.starts_with(b"DIRC")
            && digest(&bytes) == fs::read_to_string(bundle.join("index.sha256"))?,
        "invalid seed index"
    );
    let entries = u32::from_be_bytes(bytes[8..12].try_into()?);
    Ok((bytes, entries))
}

fn stage(parent: &Path) -> Result<TempDir> {
    Ok(tempfile::Builder::new()
        .prefix(".strata-worktree-")
        .permissions(fs::Permissions::from_mode(0o700))
        .tempdir_in(parent)?)
}

const WARM_STAGE_PREFIX: &str = ".warm-building-";
const WARM_STAGE_ID_LEN: usize = 32;
const WARM_STAGE_MARKER: &str = ".anton-warm-attempt";
const WARM_STAGE_SIGNATURE: &[u8] = b"anton-warm-stage-v1\n";
#[cfg(target_os = "macos")]
const WARM_STAGE_DONOR: &str = "apfs-donor";

fn warm_stage(directory: &Path) -> Result<TempDir> {
    // A Git child can outlive its worker. Give every attempt an exclusive,
    // unpredictable path so a delayed child cannot reach a later attempt.
    let attempt = tempfile::Builder::new()
        .prefix(WARM_STAGE_PREFIX)
        .rand_bytes(WARM_STAGE_ID_LEN)
        .permissions(fs::Permissions::from_mode(0o700))
        .tempdir_in(directory)?;
    OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(attempt.path().join(WARM_STAGE_MARKER))?
        .write_all(WARM_STAGE_SIGNATURE)?;
    Ok(attempt)
}

// The caller holds the lock of this owner-checked Rust seed cache.
fn reclaim_warm_stage(entry: &fs::DirEntry) -> Result<bool> {
    if !entry
        .file_name()
        .as_bytes()
        .strip_prefix(WARM_STAGE_PREFIX.as_bytes())
        .is_some_and(|id| id.len() == WARM_STAGE_ID_LEN && id.iter().all(u8::is_ascii_alphanumeric))
        || !entry.file_type()?.is_dir()
    {
        return Ok(false);
    }
    let path = entry.path();
    if private(&path).is_err() {
        return Ok(false);
    }
    let Ok(mut marker) = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path.join(WARM_STAGE_MARKER))
    else {
        return Ok(false);
    };
    let info = marker.metadata()?;
    if !info.is_file()
        || info.uid() != unsafe { libc::getuid() }
        || info.mode() & 0o077 != 0
        || info.len() != WARM_STAGE_SIGNATURE.len() as u64
    {
        return Ok(false);
    }
    let mut signature = [0; WARM_STAGE_SIGNATURE.len()];
    marker.read_exact(&mut signature)?;
    if signature != WARM_STAGE_SIGNATURE {
        return Ok(false);
    }
    let tree = path.join("tree");
    if tree
        .symlink_metadata()
        .is_ok_and(|info| info.file_type().is_symlink())
    {
        fs::remove_file(tree)?;
    } else {
        native::discard(&tree)?;
    }
    #[cfg(target_os = "macos")]
    reclaim_donor_stage(&path.join(WARM_STAGE_DONOR))?;
    fs::remove_dir_all(path)?;
    Ok(true)
}

#[cfg(target_os = "macos")]
fn reclaim_donor_stage(path: &Path) -> Result<()> {
    if absent(path) {
        return Ok(());
    }
    if path.symlink_metadata()?.file_type().is_symlink() {
        return Ok(fs::remove_file(path)?);
    }
    private(path)?;
    // macOS exposes paths such as /var through a symlink. Resolve the enclosing
    // private attempt before opening its child without following any symlinks.
    let parent = path
        .parent()
        .context("donor attempt has no parent")?
        .canonicalize()?;
    let name = path.file_name().context("donor workspace has no name")?;
    apfs_donor::clear_workspace(&parent.join(name))?;
    Ok(fs::remove_dir(path)?)
}

fn create_seed(git: &Path, repo: &Path, cache: &Path, reference: &str) -> Result<()> {
    if absent(cache) {
        DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(cache)?;
    }
    private(cache)?;
    #[cfg(target_os = "macos")]
    let cache = &cache.canonicalize()?;
    let probe = stage(cache)?;
    let mode_probe = probe.path().join("mode");
    fs::create_dir(&mode_probe)?;
    let mode = mode_probe.metadata()?.mode() & 0o777;
    probe.close()?;
    let mut attributes = None;
    let checkout = inspect(git, repo, reference, mode, &mut attributes, None)?;
    let directory = cache_directory(cache, &checkout.common, true)?;
    let _lock = lock(&directory, libc::LOCK_EX)?;
    for entry in fs::read_dir(&directory)? {
        reclaim_warm_stage(&entry?)?;
    }
    let bundle = directory.join(&checkout.key);
    if !absent(&bundle) {
        read_index(&bundle)?;
        return Ok(());
    }
    let building = warm_stage(&directory)?;
    let root = building.path().join("tree");
    let index = building.path().join("index");
    let build = (|| -> Result<()> {
        native::create(&root)?;
        fs::set_permissions(&root, fs::Permissions::from_mode(mode))?;
        let command = || {
            let mut command = private_git(git, repo);
            command
                .env("GIT_INDEX_FILE", &index)
                .env("GIT_WORK_TREE", &root);
            command
        };
        let tree = checked(command().args(["ls-tree", "-rz", &checkout.tree]))?;
        // Gitlinks get native creation, including all submodule behavior.
        ensure!(
            !tree
                .split(|byte| *byte == 0)
                .any(|row| row.starts_with(b"160000 commit ")),
            "submodule"
        );
        checked(command().args(["read-tree", &checkout.tree]))?;
        // Keep read-tree's empty stat data so Git verifies the cloned files.
        checked(command().args(["checkout-index", "--all"]))?;
        #[cfg(target_os = "linux")]
        let _ = donor::share(repo, &root, &tree);
        #[cfg(target_os = "macos")]
        {
            let donor_scratch = building.path().join(WARM_STAGE_DONOR);
            DirBuilder::new().mode(0o700).create(&donor_scratch)?;
            let sharing = apfs_donor::share(repo, &root, &donor_scratch, &tree);
            reclaim_donor_stage(&donor_scratch)?;
            if sharing.is_err() {
                // Even a failed post-swap rollback cannot publish an uncertain seed.
                native::discard(&root)?;
                native::create(&root)?;
                fs::set_permissions(&root, fs::Permissions::from_mode(mode))?;
                checked(command().args(["checkout-index", "--all"]))?;
            }
        }
        ensure!(
            inspect(git, repo, reference, mode, &mut attributes, None)? == checkout,
            "checkout inputs changed"
        );
        fs::set_permissions(&index, fs::Permissions::from_mode(0o400))?;
        fs::write(
            building.path().join("index.sha256"),
            digest(&fs::read(index)?),
        )?;
        native::seal(&root)?;
        native::rename(building.path(), &bundle)
    })();
    native::discard(&root)?;
    build?;
    let mut others = Vec::new();
    for item in fs::read_dir(&directory)? {
        let item = item?;
        if item.path() != bundle
            && item.file_name().as_bytes().len() == 64
            && hex(item.file_name().as_bytes())
            && item.file_type()?.is_dir()
        {
            others.push((item.metadata()?.modified()?, item.path()));
        }
    }
    others.sort_unstable_by(|a, b| b.cmp(a));
    for (_, obsolete) in others.into_iter().skip(3) {
        private(&obsolete)?;
        native::discard(&obsolete.join("tree"))?;
        fs::remove_dir_all(obsolete)?;
    }
    Ok(())
}

pub fn warm(git: &Path, repo: &Path, cache: &Path, reference: &str) -> Result<bool> {
    Ok(create_seed(
        git,
        &repo.canonicalize()?,
        &std::path::absolute(cache)?,
        reference,
    )
    .is_ok())
}

/// Reclaim complete seed bundles and marked warm attempts under the per-repository lock.
pub fn clear(state: &Path) -> Result<usize> {
    private(state)?;
    let seeds = state.join("seeds");
    if absent(&seeds) {
        return Ok(0);
    }
    let info = seeds.symlink_metadata()?;
    ensure!(
        info.is_dir() && info.uid() == unsafe { libc::getuid() } && info.mode() & 0o022 == 0,
        "unexpected seed root"
    );
    let mut removed = 0;
    for entry in fs::read_dir(&seeds)? {
        let entry = entry?;
        let id = entry.file_name();
        if id.as_bytes().len() != 64 || !hex(id.as_bytes()) || !entry.file_type()?.is_dir() {
            continue;
        }
        let outer = entry.path();
        private(&outer)?;
        let mut directories = vec![outer.join(&id)];
        let rust = outer.join("rust-v1");
        if !absent(&rust) {
            private(&rust)?;
            directories.push(rust.join(&id));
        }
        for directory in directories {
            if absent(&directory) {
                continue;
            }
            private(&directory)?;
            let _guard = lock(&directory, libc::LOCK_EX)?;
            let rust_cache = directory.starts_with(&rust);
            for item in fs::read_dir(&directory)? {
                let item = item?;
                if rust_cache && reclaim_warm_stage(&item)? {
                    continue;
                }
                let name = item.file_name();
                if name.as_bytes().len() != 64
                    || !hex(name.as_bytes())
                    || !item.file_type()?.is_dir()
                {
                    continue;
                }
                let bundle = item.path();
                read_index(&bundle)?;
                native::discard(&bundle.join("tree"))?;
                fs::remove_dir_all(bundle)?;
                removed += 1;
            }
        }
    }
    Ok(removed)
}

fn listed(git: &Path, repo: &Path, target: &Path) -> Result<bool> {
    let mut entry = b"worktree ".to_vec();
    entry.extend_from_slice(target.as_os_str().as_bytes());
    Ok(
        checked(git_command(git, repo).args(["worktree", "list", "--porcelain", "-z"]))?
            .split(|byte| *byte == 0)
            .any(|row| row == entry),
    )
}

fn write_new(path: &Path, data: &[u8]) -> Result<()> {
    Ok(OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)?
        .write_all(data)?)
}

fn gitfile_path(path: &Path) -> Vec<u8> {
    let mut bytes = path.join(".git").as_os_str().as_bytes().to_vec();
    bytes.push(b'\n');
    bytes
}

// Keep a missing directory chain private until the entire checkout can be
// published with one exclusive rename.
struct MissingParents {
    anchor: PathBuf,
    directory: File,
    suffix: PathBuf,
}

impl MissingParents {
    fn resolve(parent: &Path) -> Result<(PathBuf, Option<Self>)> {
        let mut existing = parent;
        let mut missing = Vec::new();
        let anchor = loop {
            match existing.canonicalize() {
                Ok(path) => break path,
                Err(error) if error.kind() == io::ErrorKind::NotFound && absent(existing) => {
                    let name = existing.file_name().context("ambiguous missing parent")?;
                    ensure!(
                        existing
                            .as_os_str()
                            .as_bytes()
                            .rsplit(|byte| *byte == b'/')
                            .find(|part| !part.is_empty())
                            == Some(name.as_bytes()),
                        "ambiguous missing parent"
                    );
                    missing.push(name);
                    existing = existing.parent().context("missing parent anchor")?;
                }
                Err(error) => return Err(error.into()),
            }
        };
        if missing.is_empty() {
            return Ok((anchor, None));
        }
        let directory = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW)
            .open(&anchor)?;
        let suffix = missing.into_iter().rev().collect::<PathBuf>();
        let parent = anchor.join(&suffix);
        Ok((
            parent,
            Some(Self {
                anchor,
                directory,
                suffix,
            }),
        ))
    }

    fn publish(&self, stage: &Path, cloned: &Path, target: &Path) -> Result<()> {
        let container = stage.join("publish");
        fs::create_dir(&container)?;
        let mut parent = container.clone();
        for component in self.suffix.iter() {
            parent.push(component);
            fs::create_dir(&parent)?;
        }
        let first = self
            .suffix
            .iter()
            .next()
            .context("missing publish directory")?;
        let name = target.file_name().context("missing target name")?;
        native::rename(cloned, &parent.join(name))?;
        let info = self.anchor.symlink_metadata()?;
        let original = self.directory.metadata()?;
        ensure!(
            info.is_dir() && info.dev() == original.dev() && info.ino() == original.ino(),
            "target anchor changed"
        );
        native::rename_into(&container.join(first), self.directory.as_raw_fd(), first)
    }
}

struct Prepared {
    registration: PathBuf,
    cloned: PathBuf,
    target: PathBuf,
    checkout: Checkout,
    index: Vec<u8>,
    attached: Option<String>,
    stage: TempDir,
    missing: Option<MissingParents>,
}

impl Prepared {
    fn prepare(
        git: &Path,
        repo: &Path,
        target: &Path,
        reference: &str,
        cache: &Path,
        detach: bool,
        enrolled: Option<&Path>,
    ) -> Result<Self> {
        let terminal = target
            .as_os_str()
            .as_bytes()
            .rsplit(|byte| *byte == b'/')
            .find(|part| !part.is_empty());
        ensure!(!matches!(terminal, Some(b"." | b"..")), "ambiguous target");
        let name = target.file_name().context("missing target name")?;
        let (parent, missing) = MissingParents::resolve(
            target
                .parent()
                .filter(|path| !path.as_os_str().is_empty())
                .unwrap_or(Path::new(".")),
        )?;
        let target = parent.join(name);
        ensure!(
            !target.as_os_str().as_bytes().contains(&b'\n') && absent(&target),
            "existing or ambiguous target"
        );
        let stage_parent = missing
            .as_ref()
            .map_or(parent.as_path(), |chain| chain.anchor.as_path());
        ensure!(
            stage_parent.metadata()?.mode() & 0o2000 == 0,
            "setgid target parent"
        );
        native::no_acl(stage_parent)?;
        let stage = stage(stage_parent)?;
        let registration_parent = stage.path().join("registration");
        fs::create_dir(&registration_parent)?;
        let registration_info = registration_parent.metadata()?;
        let mode = registration_info.mode() & 0o777;
        let attached = (!detach && reference != "HEAD").then(|| format!("refs/heads/{reference}"));
        let mut attributes = None;
        let checkout = inspect(
            git,
            repo,
            reference,
            mode,
            &mut attributes,
            attached.as_deref(),
        )?;
        ensure!(
            enrolled.is_none_or(|common| checkout.common == common),
            "repository changed since enrollment"
        );
        let cache = cache_directory(cache, &checkout.common, false)?;
        let bundle = cache.join(&checkout.key);
        // Concurrent readers clone the sealed bundle into separate private directories.
        let _lock = lock(&cache, libc::LOCK_SH)?;
        let (index, entries) = read_index(&bundle)?;
        let tree = bundle.join("tree");
        ensure!(
            tree.symlink_metadata()?.gid() == registration_info.gid(),
            "group differs"
        );
        let cloned = stage.path().join("prepared");
        let ready = (|| -> Result<()> {
            native::clone(&tree, &cloned, entries)?;
            // Both queries start after cloning. All checks finish before registration.
            std::thread::scope(|scope| -> Result<()> {
                let listing = std::thread::Builder::new()
                    .spawn_scoped(scope, || listed(git, repo, &target))?;
                let current = inspect(
                    git,
                    repo,
                    reference,
                    mode,
                    &mut attributes,
                    attached.as_deref(),
                );
                let listed = listing
                    .join()
                    .map_err(|_| anyhow::anyhow!("worktree listing failed"))??;
                ensure!(
                    absent(&target) && !listed && current? == checkout,
                    "checkout inputs changed"
                );
                Ok(())
            })?;
            Ok(())
        })();
        if let Err(error) = ready {
            native::discard(&cloned)?;
            return Err(error);
        }
        Ok(Self {
            registration: registration_parent.join(name),
            cloned,
            target,
            checkout,
            index,
            attached,
            stage,
            missing,
        })
    }

    fn publish(
        &self,
        git: &Path,
        admin: &Path,
        gitfile: &[u8],
        log: Result<Vec<u8>>,
    ) -> Result<Vec<u8>> {
        let expected = self.attached.as_ref().map_or_else(
            || self.checkout.commit.clone(),
            |name| format!("ref: {name}"),
        );
        ensure!(
            fs::read(admin.join("HEAD"))? == format!("{expected}\n").as_bytes(),
            "unexpected HEAD"
        );
        let log = log?;
        let (head, summary) = log.split_at(
            log.iter()
                .position(|b| *b == 0)
                .context("invalid Git summary")?,
        );
        ensure!(head == self.checkout.commit.as_bytes(), "branch moved");
        write_new(&self.cloned.join(".git"), gitfile)?;
        // Git fills its own stat cache on first inspection. Prepopulating it
        // here can hide a same-size edit if a later caller disables ctime checks.
        write_new(&admin.join("index"), &self.index)?;
        // Finish the private ref write before touching the registered branch.
        checked(private_git(git, &self.registration).args([
            "update-ref",
            "--no-deref",
            "-m",
            "reset: updating ORIG_HEAD",
            "ORIG_HEAD",
            &self.checkout.commit,
        ]))?;
        if self.attached.is_some() {
            checked(private_git(git, &self.registration).args([
                "update-ref",
                "-m",
                "reset: moving to HEAD",
                "HEAD",
                &self.checkout.commit,
                &self.checkout.commit,
            ]))?;
        }
        if let Some(missing) = &self.missing {
            missing.publish(self.stage.path(), &self.cloned, &self.target)?;
        } else {
            native::rename(&self.cloned, &self.target)?;
        }
        Ok(summary[1..].to_owned())
    }
}

pub struct AddOptions<'a> {
    pub detach: bool,
    pub locked: bool,
    pub reason: Option<&'a str>,
    pub checkout_workers: bool,
}

pub fn try_add(
    git: &Path,
    repo: &Path,
    target: &Path,
    reference: &str,
    cache: &Path,
    options: AddOptions<'_>,
) -> Result<Option<i32>> {
    try_add_enrolled(git, repo, target, reference, cache, options, None)
}

pub fn try_add_enrolled(
    git: &Path,
    repo: &Path,
    target: &Path,
    reference: &str,
    cache: &Path,
    options: AddOptions<'_>,
    enrolled: Option<&Path>,
) -> Result<Option<i32>> {
    if options.reason.is_some() && !options.locked {
        return Ok(None);
    }
    let repo = repo.canonicalize()?;
    let Ok(prepared) = Prepared::prepare(
        git,
        &repo,
        target,
        reference,
        cache,
        options.detach,
        enrolled,
    ) else {
        return Ok(None);
    };
    // Retain the stage on any uncertain registration or post-publication failure.
    let stage_path = prepared.stage.path().to_owned();
    let result = add_registered(git, &repo, &prepared, reference, &options);
    if result.is_err() {
        let _ = prepared.stage.keep();
        return result.with_context(|| {
            format!(
                "Inspect worktree registration for {} and recovery directory {} before retrying",
                prepared.target.display(),
                stage_path.display()
            )
        });
    }
    native::discard(&prepared.cloned)?;
    result
}

fn add_registered(
    git: &Path,
    repo: &Path,
    prepared: &Prepared,
    reference: &str,
    options: &AddOptions<'_>,
) -> Result<Option<i32>> {
    let registration = &prepared.registration;
    let mut command = private_git(git, repo);
    if options.checkout_workers {
        command.args(["-c", "checkout.workers=0"]);
    }
    command.args(["worktree", "add", "--no-checkout", "--lock"]);
    if let Some(reason) = options.reason {
        command.arg(format!("--reason={reason}"));
    }
    if options.detach {
        command.arg("--detach");
    }
    let start = if prepared.attached.is_some() {
        reference
    } else {
        &prepared.checkout.commit
    };
    // Format the pinned object while Git creates its private registration.
    // Git still computes the live abbreviation and subject for each checkout.
    let registration_attempt = std::thread::scope(|s| -> Result<_> {
        let display = std::thread::Builder::new().spawn_scoped(s, || {
            checked(git_command(git, repo).args([
                "log",
                "-1",
                "--no-show-signature",
                "--format=%H%x00%h%x20%s",
                &prepared.checkout.commit,
            ]))
        })?;
        let registered = command.arg("--").arg(registration).arg(start).output();
        let log = display
            .join()
            .map_err(|_| anyhow::anyhow!("commit summary failed"))
            .and_then(|result| result);
        Ok((registered, log))
    });
    let Ok((output, log)) = registration_attempt else {
        return Ok(None);
    };
    let output = output?;
    if !output.status.success() {
        ensure!(
            absent(registration) && !listed(git, repo, registration)?,
            "incomplete Git registration"
        );
        return Ok(None);
    }
    let gitfile = fs::read(registration.join(".git"))?;
    let admin = absolute(
        gitfile
            .strip_prefix(b"gitdir: ")
            .and_then(|bytes| bytes.strip_suffix(b"\n"))
            .context("invalid gitfile")?,
    )?;
    let info = admin.symlink_metadata()?;
    ensure!(
        admin.parent() == Some(prepared.checkout.common.join("worktrees").as_path())
            && info.is_dir()
            && info.uid() == unsafe { libc::getuid() },
        "unexpected Git registration"
    );
    let summary = match prepared.publish(git, &admin, &gitfile, log) {
        Ok(summary) => summary,
        Err(_) => {
            let rollback = private_git(git, repo)
                .args(["worktree", "remove", "--force", "--force", "--"])
                .arg(registration)
                .output()?;
            ensure!(
                rollback.status.success() && absent(registration) && absent(&admin),
                "registration rollback failed"
            );
            return Ok(None);
        }
    };
    let gitdir = admin.join("gitdir");
    let lock_path = admin.join("gitdir.lock");
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&lock_path)?;
    let retarget = (|| -> Result<()> {
        ensure!(
            gitdir.symlink_metadata()?.is_file()
                && fs::read(&gitdir)? == gitfile_path(registration)
                && fs::read(prepared.target.join(".git"))? == gitfile,
            "registration changed"
        );
        file.write_all(&gitfile_path(&prepared.target))?;
        fs::rename(&lock_path, &gitdir)?;
        Ok(())
    })();
    if retarget.is_err() {
        let _ = fs::remove_file(&lock_path);
    }
    retarget?;
    if !options.locked {
        checked(
            git_command(git, repo)
                .args(["worktree", "unlock", "--"])
                .arg(&prepared.target),
        )?;
    }
    io::stderr().write_all(&output.stderr)?;
    io::stdout().write_all(&output.stdout)?;
    let mut stdout = io::stdout().lock();
    stdout.write_all(b"HEAD is now at ")?;
    stdout.write_all(&summary)?;
    Ok(Some(0))
}

#[cfg(test)]
mod publication_tests {
    use super::*;

    #[test]
    fn prepared_readers_share_the_seed_and_exclude_writers() {
        let root = tempfile::tempdir().unwrap();
        let first = lock(root.path(), libc::LOCK_SH).unwrap();
        let second = lock(root.path(), libc::LOCK_SH).unwrap();
        assert!(lock(root.path(), libc::LOCK_EX).is_err());
        drop(first);
        assert!(lock(root.path(), libc::LOCK_EX).is_err());
        drop(second);
        let writer = lock(root.path(), libc::LOCK_EX).unwrap();
        assert!(lock(root.path(), libc::LOCK_SH).is_err());
        drop(writer);
        assert!(lock(root.path(), libc::LOCK_EX).is_ok());
    }

    #[test]
    fn packed_replacements_match_across_read_boundaries() {
        let common = tempfile::tempdir().unwrap();
        let packed = common.path().join("packed-refs");
        let pattern = b" refs/replace/";
        let boundary = 64 * 1024;
        assert!(!has_packed_replacement(common.path()).unwrap());
        for offset in boundary - pattern.len()..=boundary + 1 {
            let mut contents = vec![b'x'; offset];
            contents.extend_from_slice(pattern);
            fs::write(&packed, contents).unwrap();
            assert!(
                has_packed_replacement(common.path()).unwrap(),
                "offset {offset}"
            );
        }
        let mut contents = vec![b'x'; 2 * boundary];
        contents.extend_from_slice(b" refs/replace");
        fs::write(&packed, contents).unwrap();
        assert!(!has_packed_replacement(common.path()).unwrap());
        fs::remove_file(&packed).unwrap();
        std::os::unix::fs::symlink("missing", &packed).unwrap();
        assert!(has_packed_replacement(common.path()).is_err());
        fs::remove_file(&packed).unwrap();
        fs::create_dir(&packed).unwrap();
        assert!(has_packed_replacement(common.path()).is_err());
    }

    #[test]
    fn a_concurrently_created_parent_keeps_its_contents() {
        let root = tempfile::tempdir().unwrap();
        let base = root.path().canonicalize().unwrap();
        let (parent, missing) = MissingParents::resolve(&base.join("project/threads")).unwrap();
        let private = stage(&base).unwrap();
        let cloned = private.path().join("clone");
        fs::create_dir(&cloned).unwrap();
        fs::create_dir(base.join("project")).unwrap();
        fs::write(base.join("project/user-file"), b"retained").unwrap();
        assert!(missing
            .unwrap()
            .publish(private.path(), &cloned, &parent.join("first"))
            .is_err());
        assert_eq!(
            fs::read(base.join("project/user-file")).unwrap(),
            b"retained"
        );
        assert!(!parent.exists());
    }
}
