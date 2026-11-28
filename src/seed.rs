//! Private filesystem seeds for Git worktrees. A miss is safe to replay only
//! before registration, or after Git has removed the temporary registration.

mod index;
mod native;

use anyhow::{ensure, Context, Result};
use sha2::{Digest, Sha256};
use std::{
    ffi::OsStr,
    fs::{self, DirBuilder, File, OpenOptions},
    io::{self, Write},
    os::{
        fd::AsRawFd,
        unix::{
            ffi::OsStrExt,
            fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt},
        },
    },
    path::{Path, PathBuf},
    process::{Command, Output},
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

fn supported_environment() -> bool {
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

fn inspect(git: &Path, repo: &Path, reference: &str, mode: u32) -> Result<Checkout> {
    ensure!(supported_environment(), "unsupported Git environment");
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
    let paths = checked(git_command(git, repo).args([
        "rev-parse",
        "--path-format=absolute",
        "--git-common-dir",
        "--git-path",
        "hooks",
        "--git-path",
        "info/attributes",
        &format!("{reference}^{{commit}}"),
        &format!("{reference}^{{tree}}"),
    ]))?;
    let rows: Vec<_> = paths
        .strip_suffix(b"\n")
        .unwrap_or(&paths)
        .split(|b| *b == b'\n')
        .collect();
    ensure!(
        rows.len() == 5 && hex(rows[3]) && hex(rows[4]),
        "ambiguous ref or path"
    );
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
    let packed = common.join("packed-refs");
    if !absent(&packed) {
        ensure!(
            !fs::read(packed)?
                .windows(b" refs/replace/".len())
                .any(|row| row == b" refs/replace/"),
            "packed replacements"
        );
    }
    let vars = checked(git_command(git, repo).args(["var", "-l"]))?;
    ensure!(absent(&absolute(rows[2])?), "local attributes");
    for key in [b"GIT_ATTR_SYSTEM=".as_slice(), b"GIT_ATTR_GLOBAL="] {
        let path = vars
            .split(|b| *b == b'\n')
            .find_map(|row| row.strip_prefix(key))
            .context("unknown attributes path")?;
        ensure!(absent(&absolute(path)?), "external attributes");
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
    let config = checked(git_command(git, repo).args(["config", "--null", "--list"]))?;
    for record in config.split(|b| *b == 0).filter(|row| !row.is_empty()) {
        let key = record.split(|b| *b == b'\n').next().unwrap();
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

fn lock(directory: &Path) -> Result<File> {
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
        unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0,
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

fn create_seed(git: &Path, repo: &Path, cache: &Path, reference: &str) -> Result<()> {
    if absent(cache) {
        DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(cache)?;
    }
    private(cache)?;
    let probe = stage(cache)?;
    let mode_probe = probe.path().join("mode");
    fs::create_dir(&mode_probe)?;
    let mode = mode_probe.metadata()?.mode() & 0o777;
    let checkout = inspect(git, repo, reference, mode)?;
    let directory = cache_directory(cache, &checkout.common, true)?;
    let _lock = lock(&directory)?;
    let bundle = directory.join(&checkout.key);
    if !absent(&bundle) {
        read_index(&bundle)?;
        return Ok(());
    }
    let building = stage(&directory)?;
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
        ensure!(
            inspect(git, repo, reference, mode)? == checkout,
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

/// Reclaim complete seed bundles. Both cache formats use a private directory,
/// a per-repository lock and a checksum-protected Git index. Leave other
/// entries (including interrupted builds and deduplication state) alone.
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
            let _guard = lock(&directory)?;
            for item in fs::read_dir(&directory)? {
                let item = item?;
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

struct Prepared {
    registration: PathBuf,
    cloned: PathBuf,
    target: PathBuf,
    checkout: Checkout,
    index: Vec<u8>,
    attached: Option<String>,
    stage: TempDir,
}

impl Prepared {
    fn prepare(
        git: &Path,
        repo: &Path,
        target: &Path,
        reference: &str,
        cache: &Path,
        detach: bool,
    ) -> Result<Self> {
        let terminal = target
            .as_os_str()
            .as_bytes()
            .rsplit(|byte| *byte == b'/')
            .find(|part| !part.is_empty());
        ensure!(!matches!(terminal, Some(b"." | b"..")), "ambiguous target");
        let name = target.file_name().context("missing target name")?;
        let parent = target
            .parent()
            .filter(|path| !path.as_os_str().is_empty())
            .unwrap_or(Path::new("."))
            .canonicalize()?;
        let target = parent.join(name);
        ensure!(
            !target.as_os_str().as_bytes().contains(&b'\n') && absent(&target),
            "existing or ambiguous target"
        );
        ensure!(
            parent.metadata()?.mode() & 0o2000 == 0,
            "setgid target parent"
        );
        native::no_acl(&parent)?;
        let stage = stage(&parent)?;
        let registration_parent = stage.path().join("registration");
        fs::create_dir(&registration_parent)?;
        let registration_info = registration_parent.metadata()?;
        let mode = registration_info.mode() & 0o777;
        let checkout = inspect(git, repo, reference, mode)?;
        let attached = if !detach && reference != "HEAD" {
            let branch = format!("refs/heads/{reference}");
            let symbolic = checked(git_command(git, repo).args([
                "rev-parse",
                "--symbolic-full-name",
                "--verify",
                reference,
            ]))?;
            ensure!(
                symbolic.strip_suffix(b"\n") == Some(branch.as_bytes()),
                "ambiguous branch"
            );
            Some(branch)
        } else {
            None
        };
        let cache = cache_directory(cache, &checkout.common, false)?;
        let bundle = cache.join(&checkout.key);
        let _lock = lock(&cache)?;
        let (index, entries) = read_index(&bundle)?;
        let tree = bundle.join("tree");
        ensure!(
            tree.symlink_metadata()?.gid() == registration_info.gid(),
            "group differs"
        );
        let cloned = stage.path().join("prepared");
        let ready = (|| -> Result<()> {
            native::clone(&tree, &cloned, entries)?;
            ensure!(
                absent(&target)
                    && !listed(git, repo, &target)?
                    && inspect(git, repo, reference, mode)? == checkout,
                "checkout inputs changed"
            );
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
        })
    }

    fn publish(&self, git: &Path, admin: &Path, gitfile: &[u8]) -> Result<Vec<u8>> {
        let expected = self.attached.as_ref().map_or_else(
            || self.checkout.commit.clone(),
            |name| format!("ref: {name}"),
        );
        ensure!(
            fs::read(admin.join("HEAD"))? == format!("{expected}\n").as_bytes(),
            "unexpected HEAD"
        );
        // Read the display summary and verify the registered commit in one Git process.
        let log = checked(git_command(git, &self.registration).args([
            "log",
            "-1",
            "--no-show-signature",
            "--format=%H%x00%h%x20%s",
            "HEAD",
        ]))?;
        let (head, summary) = log.split_at(
            log.iter()
                .position(|b| *b == 0)
                .context("invalid Git summary")?,
        );
        ensure!(head == self.checkout.commit.as_bytes(), "branch moved");
        write_new(&self.cloned.join(".git"), gitfile)?;
        // The marker, cloned files and native index must share a filesystem clock
        // for Git's racy-timestamp rules. Other layouts keep read-tree's blank stats.
        let refreshed = if admin.metadata()?.dev() == self.cloned.metadata()?.dev() {
            index::refreshed(&self.index, &self.cloned, self.checkout.commit.len() / 2)
        } else {
            None
        };
        write_new(
            &admin.join("index"),
            refreshed.as_deref().unwrap_or(&self.index),
        )?;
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
        native::rename(&self.cloned, &self.target)?;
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
    if options.reason.is_some() && !options.locked {
        return Ok(None);
    }
    let repo = repo.canonicalize()?;
    let Ok(prepared) = Prepared::prepare(git, &repo, target, reference, cache, options.detach)
    else {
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
    let output = command.arg("--").arg(registration).arg(start).output()?;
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
    let summary = match prepared.publish(git, &admin, &gitfile) {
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
