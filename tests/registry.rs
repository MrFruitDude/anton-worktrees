#![cfg(unix)]

use std::{
    fs,
    os::unix::{fs::PermissionsExt, process::CommandExt},
    path::Path,
    process::Command,
};
use strata_worktrees::registry;
use tempfile::TempDir;

fn git() -> std::path::PathBuf {
    registry::git().expect("native Git should be discoverable")
}

fn init_repo(path: &Path) {
    fs::create_dir_all(path).unwrap();
    assert!(Command::new(git())
        .args(["-C", path.to_str().unwrap(), "init", "-q"])
        .status()
        .unwrap()
        .success());
    assert!(Command::new(git())
        .args([
            "-C",
            path.to_str().unwrap(),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "--allow-empty",
            "-qm",
            "init"
        ])
        .status()
        .unwrap()
        .success());
}

#[test]
fn registry_trust_tombstones_and_atomic_latest_request() {
    let temp = TempDir::new().unwrap();
    let state = temp.path().join("state");
    fs::create_dir(&state).unwrap();
    fs::set_permissions(&state, fs::Permissions::from_mode(0o700)).unwrap();
    let repo = temp.path().join("repo");
    init_repo(&repo);

    let native_git = git();
    let common = registry::common(&native_git, &repo).unwrap();
    assert!(!registry::registered(&state, &common).unwrap());

    let root = temp.path().canonicalize().unwrap();
    let args = vec![root.as_os_str().to_owned()];
    registry::manage("watch", &args, &native_git, &state).unwrap();
    assert!(registry::can_enroll(&state, &repo).unwrap());
    assert!(registry::register(&native_git, &state, &repo, false, true).unwrap());
    assert!(registry::registered(&state, &common).unwrap());
    assert!(registry::register(&native_git, &state, &repo, true, false).unwrap());
    assert!(!registry::registered(&state, &common).unwrap());

    registry::request(&state, &common, &native_git, "feature/first").unwrap();
    registry::request(&state, &common, &native_git, "feature/latest").unwrap();
    let queued: serde_json::Value = serde_json::from_slice(
        &fs::read(registry::cache(&state, &common).join("requested.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(queued["ref"], "feature/latest");
    assert_eq!(queued["git"], native_git.to_string_lossy().as_ref());
}

#[test]
fn git_lookup_does_not_create_private_state() {
    let temp = TempDir::new().unwrap();
    let missing_state = temp.path().join("should-not-exist");
    std::env::set_var("STRATA_HOME", &missing_state);
    let found = registry::git().unwrap();
    assert!(found.is_file());
    assert!(!missing_state.exists());
    std::env::remove_var("STRATA_HOME");
}

#[test]
fn ordinary_git_dispatch_leaves_fresh_state_untouched() {
    let temp = TempDir::new().unwrap();
    let state = temp.path().join("fresh-state");
    let status = Command::new(env!("CARGO_BIN_EXE_strata-worktrees"))
        .arg("dispatch")
        .arg(git())
        .arg("--version")
        .env("STRATA_HOME", &state)
        .status()
        .unwrap();
    assert!(status.success());
    assert!(!state.exists());
}

#[test]
fn git_shim_selects_first_unique_executable_after_itself() {
    let temp = TempDir::new().unwrap();
    let before = temp.path().join("before");
    let shim_dir = temp.path().join("shim");
    let alias = temp.path().join("alias");
    let after = temp.path().join("after");
    for dir in [&before, &shim_dir, &alias, &after] {
        fs::create_dir(dir).unwrap();
    }
    let native = git();
    std::os::unix::fs::symlink(native, before.join("git")).unwrap();
    let shim = shim_dir.join("git");
    fs::copy(env!("CARGO_BIN_EXE_strata-worktrees"), &shim).unwrap();
    fs::set_permissions(&shim, fs::Permissions::from_mode(0o755)).unwrap();
    std::os::unix::fs::symlink(&shim, alias.join("git")).unwrap();
    let custom_git = after.join("git");
    fs::write(&custom_git, "#!/bin/sh\nprintf 'after-shim-git\\n'\n").unwrap();
    fs::set_permissions(&custom_git, fs::Permissions::from_mode(0o755)).unwrap();

    // An application may invoke its shim by absolute path with the same
    // native Git on both sides, for example /usr/bin and /bin on Linux.
    let duplicated = std::env::join_paths([&before, &shim_dir, &alias, &before]).unwrap();
    let native_version = Command::new(before.join("git"))
        .arg("--version")
        .output()
        .unwrap();
    let duplicated_output = Command::new(&shim)
        .arg("--version")
        .env("PATH", duplicated)
        .output()
        .unwrap();
    assert!(
        duplicated_output.status.success(),
        "{}",
        String::from_utf8_lossy(&duplicated_output.stderr)
    );
    assert_eq!(duplicated_output.stdout, native_version.stdout);

    // A distinct following executable keeps its existing priority.
    let path = std::env::join_paths([&before, &shim_dir, &alias, &before, &after]).unwrap();
    let output = Command::new(&shim)
        .arg0("git")
        .arg("--version")
        .env("PATH", path)
        .output()
        .unwrap();
    assert!(output.status.success());
    assert_eq!(
        String::from_utf8(output.stdout).unwrap(),
        "after-shim-git\n"
    );
}
