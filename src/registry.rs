use anyhow::{bail, Context, Result};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashSet};
use std::ffi::{OsStr, OsString};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

pub fn state() -> Result<PathBuf> {
    let path = std::env::var_os("STRATA_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            PathBuf::from(std::env::var_os("HOME").unwrap_or_default())
                .join(".local/share/strata-worktrees")
        });
    let path = if path.is_absolute() {
        path
    } else {
        std::env::current_dir()?.join(path)
    };
    std::fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(&path)?;
    private_state(&path)?;
    Ok(path)
}

fn private_state(path: &Path) -> Result<()> {
    let meta = fs::symlink_metadata(path)?;
    anyhow::ensure!(
        meta.is_dir()
            && !meta.file_type().is_symlink()
            && meta.uid() == unsafe { libc::getuid() }
            && meta.mode() & 0o077 == 0,
        "Strata state directory must be private and user-owned"
    );
    Ok(())
}

pub fn git() -> Result<PathBuf> {
    // This is on every ordinary Git invocation through the shim. Do not
    // initialize private state or require HOME on that hot path.
    let self_path = std::env::current_exe().ok();
    let self_meta = self_path.as_ref().and_then(|p| fs::metadata(p).ok());
    let path = std::env::var_os("PATH").unwrap_or_else(|| OsString::from("/usr/bin:/bin"));
    let mut seen = HashSet::new();
    let mut first_native = None;
    let mut found_self = false;
    for dir in std::env::split_paths(&path) {
        let candidate = if dir.as_os_str().is_empty() {
            PathBuf::from(".")
        } else {
            dir
        };
        let item = candidate.join("git");
        let Ok(meta) = fs::metadata(&item) else {
            continue;
        };
        if !meta.is_file() || !is_executable(&item) || !seen.insert((meta.dev(), meta.ino())) {
            continue;
        }
        if self_meta
            .as_ref()
            .is_some_and(|m| m.dev() == meta.dev() && m.ino() == meta.ino())
        {
            found_self = true;
            continue;
        }
        let path = if item.is_absolute() {
            item
        } else {
            fs::canonicalize(item)?
        };
        if first_native.is_none() {
            first_native = Some(path.clone());
        }
        if found_self {
            return Ok(path);
        }
    }
    if !found_self {
        if let Some(path) = first_native {
            return Ok(path);
        }
    }
    bail!("native Git executable missing after Strata shim in PATH")
}

fn is_executable(path: &Path) -> bool {
    use std::os::unix::ffi::OsStrExt;
    std::ffi::CString::new(path.as_os_str().as_bytes())
        .ok()
        .is_some_and(|path| unsafe { libc::access(path.as_ptr(), libc::X_OK) == 0 })
}
fn same_file(a: &Path, b: &Path) -> bool {
    fs::metadata(a)
        .and_then(|x| fs::metadata(b).map(|y| x.dev() == y.dev() && x.ino() == y.ino()))
        .unwrap_or(false)
}

fn private_dir(path: &Path) -> Result<()> {
    let created = match fs::create_dir(path) {
        Ok(()) => true,
        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => false,
        Err(error) => return Err(error.into()),
    };
    if created {
        fs::set_permissions(path, fs::Permissions::from_mode(0o700))?;
    }
    let meta = fs::symlink_metadata(path)?;
    anyhow::ensure!(
        meta.is_dir()
            && !meta.file_type().is_symlink()
            && meta.uid() == unsafe { libc::getuid() }
            && meta.mode() & 0o077 == 0,
        "Strata cache directory must be private and user-owned"
    );
    Ok(())
}

/// Save the latest safe missed checkout ref for background warming.
/// This does not execute Git and performs no work on ordinary Git calls.
pub fn request(state: &Path, common: &Path, git: &Path, reference: &str) -> Result<()> {
    private_state(state)?;
    anyhow::ensure!(safe_reference(reference), "unsafe Git reference");
    anyhow::ensure!(
        fs::metadata(common)?.uid() == unsafe { libc::getuid() },
        "repository is not owned by current user"
    );

    // Never let a request redirect the worker to an arbitrary executable.
    let allowed = [
        self::git()?,
        PathBuf::from("/usr/bin/git"),
        #[cfg(target_os = "macos")]
        PathBuf::from("/opt/homebrew/bin/git"),
        #[cfg(target_os = "macos")]
        PathBuf::from("/usr/local/bin/git"),
    ];
    anyhow::ensure!(
        allowed.iter().any(|candidate| same_file(candidate, git)),
        "requested Git executable is not a trusted native Git"
    );

    let cache = cache(state, common);
    let seeds = state.join("seeds");
    private_dir(&seeds)?;
    private_dir(&cache)?;
    let payload = json!({"ref": reference, "git": git});
    atomic_json(&cache, &cache.join("requested.json"), &payload)
}

fn run(git: &Path, repo: &Path, args: &[&str]) -> Result<Vec<u8>> {
    let output = Command::new(git)
        .arg("-C")
        .arg(repo)
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .env("GIT_OPTIONAL_LOCKS", "0")
        .output()
        .with_context(|| format!("run Git in {}", repo.display()))?;
    anyhow::ensure!(
        output.status.success(),
        "Git command failed in {}",
        repo.display()
    );
    Ok(output.stdout)
}

pub fn common(git: &Path, repo: &Path) -> Result<PathBuf> {
    let bytes = run(
        git,
        repo,
        &["rev-parse", "--path-format=absolute", "--git-common-dir"],
    )?;
    owned_common(&bytes)
}

fn owned_common(bytes: &[u8]) -> Result<PathBuf> {
    let line = bytes.strip_suffix(b"\n").unwrap_or(bytes);
    let path = PathBuf::from(OsStr::from_bytes(line));
    let path = fs::canonicalize(path)?;
    anyhow::ensure!(
        path.to_str().is_some(),
        "repository path is not valid UTF-8"
    );
    let meta = fs::metadata(&path)?;
    anyhow::ensure!(
        meta.uid() == unsafe { libc::getuid() },
        "repository is not owned by current user"
    );
    Ok(path)
}

#[cfg(target_os = "linux")]
fn worktree_location(git: &Path, repo: &Path) -> Result<(PathBuf, bool)> {
    let bytes = run(git, repo, crate::linux_worker::LOCATION_ARGS)?;
    let (inside, common) = bytes
        .strip_prefix(b"true\n")
        .map(|rest| (true, rest))
        .or_else(|| bytes.strip_prefix(b"false\n").map(|rest| (false, rest)))
        .context("invalid Git worktree location")?;
    Ok((owned_common(common)?, inside))
}
pub fn cache(state: &Path, common: &Path) -> PathBuf {
    let mut hash = Sha256::new();
    hash.update(common.as_os_str().as_bytes());
    state.join("seeds").join(format!("{:x}", hash.finalize()))
}
fn registry_path(state: &Path) -> PathBuf {
    state.join("repositories.json")
}
fn read_registry(state: &Path) -> Result<BTreeMap<String, Option<String>>> {
    let path = registry_path(state);
    if !path.exists() {
        return Ok(BTreeMap::new());
    }
    let data = fs::read(path)?;
    let value: Value = serde_json::from_slice(&data)?;
    let mut result = BTreeMap::new();
    for (key, val) in value.as_object().context("registry must be an object")? {
        result.insert(key.clone(), val.as_str().map(str::to_owned));
    }
    Ok(result)
}
fn atomic_json(state: &Path, path: &Path, value: &Value) -> Result<()> {
    let mut f = tempfile::NamedTempFile::new_in(state)?;
    serde_json::to_writer(&mut f, value)?;
    f.write_all(b"\n")?;
    f.as_file().sync_all()?;
    f.persist(path)?;
    std::fs::File::open(state)?.sync_all()?;
    Ok(())
}
struct Lock {
    _file: _FileLock,
}
struct _FileLock(std::fs::File);
impl Lock {
    fn exclusive(state: &Path, name: &str, try_only: bool) -> Result<Option<Self>> {
        let file = OpenOptions::new()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .mode(0o600)
            .open(state.join(name))?;
        let op = libc::LOCK_EX | if try_only { libc::LOCK_NB } else { 0 };
        if unsafe { libc::flock(std::os::fd::AsRawFd::as_raw_fd(&file), op) } != 0 {
            let e = std::io::Error::last_os_error();
            if try_only && e.kind() == std::io::ErrorKind::WouldBlock {
                return Ok(None);
            }
            return Err(e.into());
        }
        Ok(Some(Self {
            _file: _FileLock(file),
        }))
    }
}
impl Drop for _FileLock {
    fn drop(&mut self) {
        unsafe {
            libc::flock(std::os::fd::AsRawFd::as_raw_fd(&self.0), libc::LOCK_UN);
        }
    }
}

fn watched(state: &Path) -> Result<Vec<PathBuf>> {
    let p = state.join("trusted-roots.json");
    if !p.exists() {
        return Ok(Vec::new());
    }
    Ok(serde_json::from_slice::<Vec<PathBuf>>(&fs::read(p)?)?)
}
pub fn can_enroll(state: &Path, cwd: &Path) -> Result<bool> {
    private_state(state)?;
    let cwd = fs::canonicalize(cwd)?;
    Ok(watched(state)?
        .iter()
        .any(|root| cwd == *root || cwd.starts_with(root)))
}
pub fn registered(state: &Path, common: &Path) -> Result<bool> {
    private_state(state)?;
    let key = common
        .to_str()
        .context("repository path is not valid UTF-8")?;
    Ok(read_registry(state)?.get(key).is_some_and(Option::is_some))
}

pub fn register(
    git: &Path,
    state: &Path,
    repo: &Path,
    remove: bool,
    automatic: bool,
) -> Result<bool> {
    private_state(state)?;
    let common_path = common(git, repo)?;
    let meta = fs::metadata(repo)?;
    anyhow::ensure!(
        meta.uid() == unsafe { libc::getuid() },
        "repository is not owned by current user"
    );
    let mut top = fs::canonicalize(repo)?;
    if !remove {
        let rows = run(git, repo, &["worktree", "list", "--porcelain", "-z"])?;
        if let Some(row) = rows
            .split(|b| *b == 0)
            .find(|r| r.starts_with(b"worktree "))
        {
            let main = PathBuf::from(OsStr::from_bytes(&row[9..]));
            if main.is_dir()
                && fs::symlink_metadata(main.join(".git")).is_ok()
                && common(git, &main)? == common_path
            {
                top = fs::canonicalize(main)?;
            }
        }
    }
    let _lock =
        Lock::exclusive(state, "registry.lock", false)?.context("registry lock unavailable")?;
    let mut entries = read_registry(state)?;
    let key = common_path
        .to_str()
        .context("repository path is not valid UTF-8")?
        .to_owned();
    if automatic && (entries.contains_key(&key) || !can_enroll(state, &common_path)?) {
        return Ok(false);
    }
    if remove {
        entries.insert(key, None);
    } else {
        entries.insert(
            key,
            Some(
                top.to_str()
                    .context("repository path is not valid UTF-8")?
                    .to_owned(),
            ),
        );
    }
    let value = serde_json::to_value(entries)?;
    atomic_json(state, &registry_path(state), &value)?;
    Ok(true)
}

pub fn manage(command: &str, args: &[OsString], git: &Path, state: &Path) -> Result<()> {
    private_state(state)?;
    match command {
        "register" | "unregister" => {
            let repo = args.first().context("repository path required")?;
            register(git, state, Path::new(repo), command == "unregister", false)?;
        }
        "watch" | "unwatch" => {
            let root =
                fs::canonicalize(PathBuf::from(args.first().context("directory required")?))?;
            let meta = fs::metadata(&root)?;
            anyhow::ensure!(
                meta.is_dir() && meta.uid() == unsafe { libc::getuid() },
                "expected an owned directory"
            );
            let _lock = Lock::exclusive(state, "registry.lock", false)?
                .context("registry lock unavailable")?;
            let mut roots = watched(state)?;
            if command == "watch" {
                if !roots.contains(&root) {
                    roots.push(root)
                }
            } else {
                roots.retain(|r| r != &root)
            }
            roots.sort();
            roots.dedup();
            atomic_json(
                state,
                &state.join("trusted-roots.json"),
                &serde_json::to_value(roots)?,
            )?;
        }
        "status" => {
            let entries = read_registry(state)?;
            let registered: BTreeMap<_, _> = entries.iter().filter(|(_, v)| v.is_some()).collect();
            let excluded: Vec<_> = entries
                .iter()
                .filter(|(_, v)| v.is_none())
                .map(|(k, _)| k)
                .collect();
            println!(
                "{}",
                json!({"state":state,"registered":registered,"excluded":excluded,"trusted_roots":watched(state)?,"shim_directory":state.join("bin")})
            );
        }
        "warm" | "maintain" => maintenance(command == "warm", !args.is_empty(), git, state)?,
        "clear-seeds" => {
            let _guard = Lock::exclusive(state, "maintenance.lock", false)?
                .context("maintenance is already running")?;
            println!("{{\"removed_bundles\":{}}}", crate::seed::clear(state)?);
        }
        _ => bail!("unknown Strata command {command}"),
    }
    Ok(())
}

fn maintenance(warm_only: bool, backlog: bool, git: &Path, state: &Path) -> Result<()> {
    let Some(_guard) = Lock::exclusive(state, "maintenance.lock", true)? else {
        return Ok(());
    };
    let entries = read_registry(state)?;
    #[cfg(not(target_os = "linux"))]
    let _ = (backlog, warm_only);
    #[cfg(target_os = "linux")]
    let roots = watched(state)?;
    #[cfg(target_os = "linux")]
    let entries = if !warm_only && !roots.is_empty() {
        let mut cursor: Value = fs::read(state.join("discovery.json"))
            .ok()
            .and_then(|b| serde_json::from_slice(&b).ok())
            .unwrap_or_else(|| json!({}));
        let known: HashSet<PathBuf> = entries.keys().map(PathBuf::from).collect();
        let previous = cursor.clone();
        for repo in crate::discovery::discover(git, &roots, &known, &mut cursor)? {
            if let Err(error) = register(git, state, &repo, false, true) {
                eprintln!("strata discovery registration skipped: {error:#}");
            }
        }
        if cursor != previous {
            atomic_json(state, &state.join("discovery.json"), &cursor)?;
        }
        read_registry(state)?
    } else {
        entries
    };
    #[cfg(target_os = "linux")]
    let started = std::time::Instant::now();
    #[cfg(target_os = "linux")]
    let mut pending = std::collections::VecDeque::new();
    for (common, root) in entries {
        let Some(root) = root else { continue };
        match maintain_repo(
            warm_only,
            false,
            git,
            state,
            Path::new(&common),
            Path::new(&root),
        ) {
            #[cfg(target_os = "linux")]
            Ok(true) if backlog => pending.push_back((common, root)),
            Ok(_) => {}
            Err(error) => eprintln!("strata maintenance skipped {common}: {error:#}"),
        }
    }
    #[cfg(target_os = "linux")]
    for _ in 0..7 {
        let Some((common, root)) = pending.pop_front() else {
            break;
        };
        // Start extra slices only during the first two seconds. An in-flight
        // slice keeps the ordinary file, byte and index limits.
        if started.elapsed() >= std::time::Duration::from_secs(2) {
            break;
        }
        if read_registry(state)?.get(&common).and_then(Option::as_ref) != Some(&root) {
            continue;
        }
        match maintain_repo(
            false,
            true,
            git,
            state,
            Path::new(&common),
            Path::new(&root),
        ) {
            Ok(true) => pending.push_back((common, root)),
            Ok(false) => {}
            Err(error) => eprintln!("strata maintenance skipped {common}: {error:#}"),
        }
    }
    Ok(())
}

fn maintain_repo(
    warm_only: bool,
    continuation: bool,
    git: &Path,
    state: &Path,
    common_path: &Path,
    root: &Path,
) -> Result<bool> {
    #[cfg(target_os = "linux")]
    let identity = (!warm_only)
        .then(|| crate::linux_worker::CheckoutIdentity::read(root))
        .flatten();
    #[cfg(target_os = "linux")]
    let (observed_common, inside_worktree) = if identity.is_some() {
        worktree_location(git, root)?
    } else {
        (common(git, root)?, false)
    };
    #[cfg(not(target_os = "linux"))]
    let observed_common = {
        let _ = warm_only;
        common(git, root)?
    };
    if observed_common != common_path {
        return Ok(false);
    }
    let cache = cache(state, common_path);
    private_dir(&state.join("seeds"))?;
    private_dir(&cache)?;
    let request = if continuation {
        None
    } else {
        take_request(&cache)?
    };
    #[cfg(target_os = "linux")]
    let identity = identity.filter(|_| request.is_none());
    if let Some((reference, requested_git)) = request {
        if let Some(selected) = trusted_git(git, &requested_git) {
            let warmed = crate::seed::warm(&selected, root, &cache, &reference)?;
            println!("{}", json!({"requested_warm": warmed}));
        }
    }
    #[cfg(any(target_os = "macos", not(target_os = "linux")))]
    {
        let ok = crate::seed::warm(git, root, &cache, "HEAD")?;
        println!("{}", json!({"warm":ok}));
    }
    #[cfg(target_os = "linux")]
    {
        if warm_only {
            let ok = crate::seed::warm(git, root, &cache, "HEAD")?;
            println!("{}", json!({"warm":ok}));
        }
        if !warm_only {
            let r = crate::linux_worker::scan_with_location(
                git,
                root,
                &cache.join("dedup"),
                2048,
                128 << 20,
                2,
                identity
                    .as_ref()
                    .map(|checkout| crate::linux_worker::WorktreeLocation {
                        checkout,
                        root,
                        common: &observed_common,
                        inside_worktree,
                    }),
            )?;
            println!("{r}");
            return Ok(r["status"] == "limited");
        }
    }
    Ok(false)
}

fn safe_reference(reference: &str) -> bool {
    !reference.is_empty()
        && reference.len() <= 1024
        && !reference.starts_with('-')
        && !reference.contains("..")
        && !reference.contains("@{")
        && !reference.ends_with('/')
        && !reference.ends_with('.')
        && !reference.contains("//")
        && reference
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._/-~^".contains(&b))
}

fn trusted_git(default: &Path, requested: &Path) -> Option<PathBuf> {
    let candidates = vec![default.to_path_buf(), PathBuf::from("/usr/bin/git")];
    #[cfg(target_os = "macos")]
    let candidates = [
        candidates,
        vec![
            PathBuf::from("/opt/homebrew/bin/git"),
            PathBuf::from("/usr/local/bin/git"),
        ],
    ]
    .concat();
    candidates
        .into_iter()
        .find(|path| same_file(path, requested))
}

fn take_request(cache: &Path) -> Result<Option<(String, PathBuf)>> {
    let request = cache.join("requested.json");
    if !request.exists() {
        return Ok(None);
    }
    let temp = tempfile::NamedTempFile::new_in(cache)?;
    let parked = temp.path().to_path_buf();
    drop(temp);
    match fs::rename(&request, &parked) {
        Ok(()) => {}
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error.into()),
    }
    let result = (|| -> Result<_> {
        let value: Value = serde_json::from_slice(&fs::read(&parked)?)?;
        let reference = value
            .get("ref")
            .and_then(Value::as_str)
            .context("invalid queued ref")?;
        let git = value
            .get("git")
            .and_then(Value::as_str)
            .context("invalid queued Git path")?;
        anyhow::ensure!(safe_reference(reference), "unsafe queued Git reference");
        Ok(Some((reference.to_owned(), PathBuf::from(git))))
    })();
    let _ = fs::remove_file(parked);
    result
}
