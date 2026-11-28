#![cfg(target_os = "linux")]

use std::{
    fs,
    os::unix::fs::{symlink, FileExt, MetadataExt},
    path::Path,
    process::Command,
};

use strata_worktrees::linux_worker::scan;

fn git(repo: &Path, args: &[&str]) {
    let output = Command::new("git")
        .arg("-C")
        .arg(repo)
        .args(args)
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
}

#[test]
fn native_btrfs_index_and_byte_budgets_resume() {
    let base = tempfile::tempdir_in(
        std::env::var_os("READY_TEST_TMP")
            .or_else(|| std::env::var_os("HOME"))
            .unwrap(),
    )
    .unwrap();
    let repo = base.path().join("repo");
    let dest = base.path().join("linked");
    let state = base.path().join("state");
    fs::create_dir(&repo).unwrap();
    let slice = |max_indexes| scan(Path::new("git"), &repo, &state, 1, 4096, max_indexes).unwrap();
    git(&repo, &["init", "-q"]);
    let initial = slice(1);
    if matches!(
        initial["status"].as_str(),
        Some("unsupported_filesystem" | "unsupported_kernel" | "unsupported_platform")
    ) {
        eprintln!("Btrfs worker fixture skipped: {initial}");
        return;
    }

    fs::create_dir(repo.join("nested")).unwrap();
    let payload: Vec<u8> = (0u32..8192)
        .flat_map(|i| i.wrapping_mul(2_654_435_761).to_le_bytes())
        .collect();
    fs::write(repo.join("nested/payload"), &payload).unwrap();
    fs::write(repo.join("mismatch"), &payload).unwrap();
    git(&repo, &["add", "."]);
    git(
        &repo,
        &[
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "base",
        ],
    );
    git(
        &repo,
        &["worktree", "add", "-q", "--detach", dest.to_str().unwrap()],
    );
    let other = base.path().join("other");
    fs::rename(dest.join("nested"), &other).unwrap();
    symlink(&other, dest.join("nested")).unwrap();
    fs::write(dest.join("mismatch"), vec![0; payload.len()]).unwrap();

    let first = slice(1);
    assert_eq!(first["reindexed_worktrees"], 1);
    assert_eq!(first["files_checked"], 0);
    assert_eq!(first["status"], "limited");
    let mut second = slice(1);
    assert_eq!(second["reindexed_worktrees"], 1);
    assert_eq!(second["bytes_accepted"], 0);
    second = slice(1);
    assert_eq!(second["bytes_accepted"], 0);
    assert_eq!(second["status"], "complete");
    assert_eq!(fs::read(other.join("payload")).unwrap(), payload);

    fs::remove_file(dest.join("nested")).unwrap();
    fs::rename(other, dest.join("nested")).unwrap();
    // Force a normal index update and requeue the restored file.
    git(
        &dest,
        &["update-index", "--assume-unchanged", "nested/payload"],
    );
    let target = dest.join("nested/payload");
    let before = fs::metadata(&target).unwrap();
    let mut accepted = 0;
    let mut mapped_shared = 0;
    for _ in 0..16 {
        let result = slice(1);
        assert!(result["files_checked"].as_u64().unwrap() <= 1);
        assert!(result["bytes_submitted"].as_u64().unwrap() <= 4096);
        accepted += result["bytes_accepted"].as_u64().unwrap();
        mapped_shared += result["bytes_skipped_mapped_shared"].as_u64().unwrap();
        if result["status"] == "idle" {
            assert_eq!(result["reindexed_worktrees"], 0);
            break;
        }
    }
    assert_eq!(accepted, payload.len() as u64);
    assert_eq!(mapped_shared, 0);
    let after = fs::metadata(&target).unwrap();
    assert_eq!(
        (
            before.ino(),
            before.ctime(),
            before.ctime_nsec(),
            before.atime_nsec()
        ),
        (
            after.ino(),
            after.ctime(),
            after.ctime_nsec(),
            after.atime_nsec()
        )
    );
    assert_eq!(fs::read(&target).unwrap(), payload);
    assert_eq!(
        fs::read(dest.join("mismatch")).unwrap(),
        vec![0; payload.len()]
    );
    assert_eq!(slice(1)["status"], "idle");

    git(
        &dest,
        &["update-index", "--no-assume-unchanged", "nested/payload"],
    );
    assert_eq!(slice(1)["limited"], true);
    let partial = slice(1);
    assert_eq!(partial["bytes_accepted"], 0);
    assert_eq!(partial["bytes_submitted"], 0);
    assert_eq!(partial["bytes_skipped_mapped_shared"], 4096);
    assert_eq!(partial["limited"], true);

    let writer = fs::OpenOptions::new().write(true).open(&target).unwrap();
    writer.write_all_at(b"live edit", 4096).unwrap();
    writer.sync_all().unwrap();
    let mut observed_shared = 0;
    let mut observed_submitted = 0;
    let mut observed_accepted = 0;
    let mut final_status = serde_json::Value::Null;
    for _ in 0..16 {
        let resumed = slice(1);
        observed_shared += resumed["bytes_skipped_mapped_shared"].as_u64().unwrap();
        observed_submitted += resumed["bytes_submitted"].as_u64().unwrap();
        observed_accepted += resumed["bytes_accepted"].as_u64().unwrap();
        final_status = resumed["status"].clone();
        if final_status == "complete" || final_status == "idle" {
            break;
        }
    }
    assert!(observed_shared > 0);
    assert_eq!(observed_submitted, 4096);
    assert_eq!(observed_accepted, 0);
    assert_eq!(final_status, "complete");
    assert_eq!(&fs::read(target).unwrap()[4096..4105], b"live edit");
    assert_eq!(fs::read(repo.join("nested/payload")).unwrap(), payload);
}
