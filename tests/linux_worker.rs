#![cfg(target_os = "linux")]

use std::{
    collections::BTreeMap,
    fs,
    io::ErrorKind,
    os::unix::fs::{symlink, FileExt, MetadataExt},
    path::{Path, PathBuf},
    process::Command,
};

use strata_worktrees::linux_worker::scan;

fn git(repo: &Path, args: &[&str]) -> Vec<u8> {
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
    output.stdout
}

fn worker_database(state: &Path) -> PathBuf {
    fs::read_dir(state.join("strata-worktree-worker"))
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .find(|path| path.extension().is_some_and(|value| value == "sqlite3"))
        .unwrap()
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

#[test]
fn a_shared_partial_final_block_needs_no_kernel_comparison() {
    let base = tempfile::tempdir_in(
        std::env::var_os("READY_TEST_TMP")
            .or_else(|| std::env::var_os("HOME"))
            .unwrap(),
    )
    .unwrap();
    let repo = base.path().join("repo");
    let linked = base.path().join("linked");
    let state = base.path().join("state");
    fs::create_dir(&repo).unwrap();
    git(&repo, &["init", "-q"]);
    let pass = || scan(Path::new("git"), &repo, &state, 8, 8193, 2).unwrap();
    let initial = pass();
    if initial["status"]
        .as_str()
        .unwrap()
        .starts_with("unsupported")
    {
        assert!(
            std::env::var_os("STRATA_REQUIRE_NATIVE").is_none(),
            "{initial}"
        );
        return;
    }

    let payload: Vec<_> = (0u32..16385)
        .flat_map(|i| i.wrapping_mul(2_654_435_761).to_le_bytes())
        .collect();
    let source = repo.join("asset");
    fs::write(&source, &payload).unwrap();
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
            "asset",
        ],
    );
    git(
        &repo,
        &[
            "worktree",
            "add",
            "-q",
            "--detach",
            linked.to_str().unwrap(),
        ],
    );
    let destination = linked.join("asset");
    assert!(Command::new("cp")
        .arg("--reflink=always")
        .arg(&source)
        .arg(&destination)
        .status()
        .unwrap()
        .success());
    fs::File::open(&destination).unwrap().sync_all().unwrap();
    let mut skipped = 0;
    for _ in 0..16 {
        let report = pass();
        assert_eq!(report["bytes_submitted"], 0);
        assert_eq!(report["bytes_accepted"], 0);
        let bytes = report["bytes_skipped_mapped_shared"].as_u64().unwrap();
        assert!(bytes <= 8193);
        skipped += bytes;
        if report["status"] == "complete" {
            break;
        }
    }
    assert_eq!(skipped, payload.len() as u64);
    let writer = fs::OpenOptions::new()
        .write(true)
        .open(&destination)
        .unwrap();
    writer
        .write_all_at(b"edit", payload.len() as u64 - 4)
        .unwrap();
    assert_eq!(fs::read(source).unwrap(), payload);
    assert_eq!(git(&linked, &["status", "--porcelain"]), b" M asset\n");
}

#[test]
fn sparse_worker_indexes_present_entries_and_skips_skip_worktree_paths() {
    let base = tempfile::tempdir_in(
        std::env::var_os("READY_TEST_TMP")
            .or_else(|| std::env::var_os("HOME"))
            .unwrap(),
    )
    .unwrap();
    let repo = base.path().join("repo");
    let linked = base.path().join("linked");
    let state = base.path().join("state");
    fs::create_dir(&repo).unwrap();
    git(&repo, &["init", "-q"]);
    let run_worker = || scan(Path::new("git"), &repo, &state, 8, 1 << 20, 2).unwrap();
    let initial = run_worker();
    if matches!(
        initial["status"].as_str(),
        Some("unsupported_filesystem" | "unsupported_kernel" | "unsupported_platform")
    ) {
        assert!(
            std::env::var_os("STRATA_REQUIRE_NATIVE").is_none(),
            "Btrfs worker fixture unavailable: {initial}"
        );
        eprintln!("Btrfs worker fixture skipped: {initial}");
        return;
    }

    let included = "included/present";
    let excluded = "excluded/hidden";
    let payload: Vec<_> = (0u32..8192)
        .flat_map(|i| i.wrapping_mul(2_654_435_761).to_le_bytes())
        .collect();
    for filename in [included, excluded] {
        let file = repo.join(filename);
        fs::create_dir(file.parent().unwrap()).unwrap();
        fs::write(file, &payload).unwrap();
    }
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
            "sparse fixture",
        ],
    );
    git(
        &repo,
        &[
            "worktree",
            "add",
            "-q",
            "--detach",
            linked.to_str().unwrap(),
        ],
    );
    git(
        &linked,
        &[
            "sparse-checkout",
            "set",
            "--cone",
            "--sparse-index",
            "included",
        ],
    );
    assert!(!linked.join(excluded).exists());
    let sparse = git(&linked, &["ls-files", "-t", "--stage", "--sparse"]);
    assert!(sparse
        .windows(b"\texcluded/\n".len())
        .any(|row| row == b"\texcluded/\n"));
    assert!(sparse
        .split(|byte| *byte == b'\n')
        .any(|row| row.starts_with(b"S 040000 ")));

    let result = run_worker();
    assert_eq!(result["reindexed_worktrees"], 2);
    assert_eq!(result["files_checked"], 1);
    assert_eq!(result["bytes_accepted"], payload.len() as u64);
    let database = worker_database(&state);
    let admin = git(&linked, &["rev-parse", "--absolute-git-dir"]);
    let common = repo.join(".git").canonicalize().unwrap();
    let admin = Path::new(
        <std::ffi::OsStr as std::os::unix::ffi::OsStrExt>::from_bytes(
            admin.strip_suffix(b"\n").unwrap(),
        ),
    );
    let linked_root = admin.strip_prefix(common).unwrap();
    let indexed = || {
        let db = rusqlite::Connection::open_with_flags(
            &database,
            rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
        )
        .unwrap();
        let version = db
            .query_row("PRAGMA user_version", [], |row| row.get::<_, i64>(0))
            .unwrap();
        assert_eq!(version, 4);
        let mut query = db
            .prepare("SELECT name FROM files JOIN path_names ON path_names.id=files.path WHERE root=? ORDER BY name")
            .unwrap();
        query
            .query_map([linked_root.as_os_str().as_encoded_bytes()], |row| {
                row.get::<_, Vec<u8>>(0)
            })
            .unwrap()
            .collect::<rusqlite::Result<Vec<_>>>()
            .unwrap()
    };
    assert_eq!(indexed(), [included.as_bytes()]);

    // A physically present entry can still have the skip-worktree bit.
    git(&linked, &["sparse-checkout", "disable"]);
    git(&linked, &["update-index", "--skip-worktree", excluded]);
    assert_eq!(
        git(&linked, &["ls-files", "-t", "--", excluded]),
        b"S excluded/hidden\n"
    );
    let target = linked.join(included);
    let mut changed = payload.clone();
    changed[0] ^= 0xff;
    fs::write(&target, &changed).unwrap();

    let result = run_worker();
    assert_eq!(result["reindexed_worktrees"], 1, "{result}");
    assert_eq!(result["files_checked"], 1);
    assert_eq!(result["bytes_accepted"], 0);
    assert_eq!(indexed(), [included.as_bytes()]);
    assert_eq!(fs::read(linked.join(excluded)).unwrap(), payload);
    assert_eq!(fs::read(repo.join(included)).unwrap(), payload);
    assert_eq!(fs::read(target).unwrap(), changed);
    assert_eq!(
        git(&linked, &["status", "--porcelain"]),
        b" M included/present\n"
    );
}

fn old_python_scan(repo: &Path, state: &Path) -> Option<serde_json::Value> {
    let implementation = Path::new(env!("CARGO_MANIFEST_DIR")).join("linux_worker.py");
    let output = match Command::new("python3")
        .args([
            "-I",
            "-B",
            "-c",
            "import json, runpy, sys; scan = runpy.run_path(sys.argv[1])['scan']; \
             print(json.dumps(scan(sys.argv[2], state_dir=sys.argv[3], max_indexes=8)))",
        ])
        .arg(implementation)
        .arg(repo)
        .arg(state)
        .output()
    {
        Ok(output) => output,
        Err(error) if error.kind() == ErrorKind::NotFound => return None,
        Err(error) => panic!("could not start Python worker: {error}"),
    };
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    Some(serde_json::from_slice(&output.stdout).unwrap())
}

#[test]
fn sparse_queue_migration_reuses_the_index_budget_and_legacy_signatures() {
    let base = tempfile::tempdir_in(
        std::env::var_os("READY_TEST_TMP")
            .or_else(|| std::env::var_os("HOME"))
            .unwrap(),
    )
    .unwrap();
    let repo = base.path().join("repo");
    let state = base.path().join("state");
    fs::create_dir(&repo).unwrap();
    let repo = repo.canonicalize().unwrap();
    git(&repo, &["init", "-q"]);
    let run_worker = |budget| scan(Path::new("git"), &repo, &state, 8, 1 << 20, budget).unwrap();
    let initial = run_worker(2);
    if matches!(
        initial["status"].as_str(),
        Some("unsupported_filesystem" | "unsupported_kernel" | "unsupported_platform")
    ) {
        assert!(
            std::env::var_os("STRATA_REQUIRE_NATIVE").is_none(),
            "Btrfs worker fixture unavailable: {initial}"
        );
        eprintln!("Btrfs worker fixture skipped: {initial}");
        return;
    }

    let excluded = "excluded/legacy";
    for filename in ["included/present", excluded] {
        let file = repo.join(filename);
        fs::create_dir(file.parent().unwrap()).unwrap();
        fs::write(&file, b"fixture bytes").unwrap();
    }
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
            "migration",
        ],
    );
    let mut linked = Vec::new();
    for suffix in ["a", "b", "c"] {
        let path = base.path().join(format!("sparse-{suffix}"));
        git(
            &repo,
            &["worktree", "add", "-q", "--detach", path.to_str().unwrap()],
        );
        let path = path.canonicalize().unwrap();
        git(
            &path,
            &[
                "sparse-checkout",
                "set",
                "--cone",
                "--sparse-index",
                "included",
            ],
        );
        let absolute = git(
            &path,
            &[
                "rev-parse",
                "--path-format=absolute",
                "--git-path",
                "index",
                "--git-path",
                "info/sparse-checkout",
            ],
        );
        let locations = String::from_utf8(absolute).unwrap();
        let mut paths = locations.lines().map(Path::new);
        assert_eq!(
            paths
                .next()
                .unwrap()
                .parent()
                .unwrap()
                .join("info/sparse-checkout"),
            paths.next().unwrap()
        );
        linked.push(path);
    }
    git(&repo, &["update-index", "--skip-worktree", excluded]);

    let python = old_python_scan(&repo, &state);
    if let Some(first) = &python {
        assert_eq!(first["reindexed_worktrees"], 4);
    } else {
        eprintln!("Python not installed. Using a synthetic legacy queue.");
        use sha2::{Digest, Sha256};
        let common = repo.join(".git").canonicalize().unwrap();
        let key = format!(
            "{:x}",
            Sha256::digest(common.as_os_str().as_encoded_bytes())
        );
        let cache = state.join("strata-worktree-worker");
        std::os::unix::fs::DirBuilderExt::mode(std::fs::DirBuilder::new().recursive(true), 0o700)
            .create(&cache)
            .unwrap();
        rusqlite::Connection::open(cache.join(format!("{key}-v2.sqlite3"))).unwrap();
        assert_eq!(run_worker(4)["reindexed_worktrees"], 4);
        let db = rusqlite::Connection::open(worker_database(&state)).unwrap();
        let object = git(&repo, &["rev-parse", "HEAD:excluded/legacy"]);
        db.execute(
            "INSERT INTO files(root,path,mode,blob,pending)
             SELECT root,?1,?2,?3,0 FROM roots",
            [
                excluded.as_bytes(),
                b"100644",
                object.strip_suffix(b"\n").unwrap(),
            ],
        )
        .unwrap();
        db.execute_batch("PRAGMA user_version=1").unwrap();
    }
    let database = worker_database(&state);
    let db = rusqlite::Connection::open(&database).unwrap();
    let version = || {
        db.query_row("PRAGMA user_version", [], |row| row.get::<_, i64>(0))
            .unwrap()
    };
    let signatures = || {
        let mut statement = db.prepare("SELECT root,signature FROM roots").unwrap();
        statement
            .query_map([], |row| {
                Ok((row.get::<_, Vec<u8>>(0)?, row.get::<_, String>(1)?))
            })
            .unwrap()
            .collect::<rusqlite::Result<BTreeMap<_, _>>>()
            .unwrap()
    };
    let has_excluded = |root: &Path| {
        db.query_row(
            "SELECT EXISTS (SELECT 1 FROM files WHERE root=? AND path=?)",
            [root.as_os_str().as_encoded_bytes(), excluded.as_bytes()],
            |row| row.get::<_, bool>(0),
        )
        .unwrap()
    };
    assert_eq!(version(), 1);
    assert!(has_excluded(&repo));
    assert!(linked.iter().all(|path| has_excluded(path)));
    let legacy = signatures();

    let first = run_worker(2);
    assert_eq!(first["reindexed_worktrees"], 2);
    assert_eq!(first["limited"], true);
    assert_eq!(version(), 2);
    let intermediate = signatures();
    assert_eq!(
        intermediate[repo.as_os_str().as_encoded_bytes()],
        legacy[repo.as_os_str().as_encoded_bytes()]
    );
    assert_eq!(
        intermediate
            .values()
            .filter(|value| value.is_empty())
            .count(),
        1
    );
    assert_eq!(linked.iter().filter(|path| has_excluded(path)).count(), 1);
    assert!(has_excluded(&repo));

    assert_eq!(run_worker(2)["reindexed_worktrees"], 1);
    assert_eq!(signatures(), legacy);
    assert!(has_excluded(&repo));
    assert!(linked.iter().all(|path| !has_excluded(path)));
    if python.is_some() {
        let resumed = old_python_scan(&repo, &state).unwrap();
        assert_eq!(resumed["reindexed_worktrees"], 0);
        assert_eq!(version(), 2);
        assert_eq!(signatures(), legacy);
        assert!(linked.iter().all(|path| !has_excluded(path)));
    }

    // A manual skip bit on an ordinary checkout is picked up on a later write.
    git(&repo, &["update-index", "--force-write-index"]);
    assert_eq!(run_worker(2)["reindexed_worktrees"], 1);
    assert!(!has_excluded(&repo));

    db.execute_batch("PRAGMA user_version=3").unwrap();
    git(&repo, &["update-index", "--no-skip-worktree", excluded]);
    let state_before = fs::read(&database).unwrap();
    assert_eq!(run_worker(2)["status"], "unsupported_state_version");
    assert_eq!(fs::read(&database).unwrap(), state_before);
}

#[test]
fn one_block_budget_finishes_changed_blob_and_preserves_writes() {
    let parent = std::env::var_os("READY_TEST_TMP")
        .or_else(|| std::env::var_os("HOME"))
        .unwrap();
    let base = tempfile::tempdir_in(parent).unwrap();
    let repo = base.path().join("repo");
    let peer = base.path().join("peer");
    let state = base.path().join("state");
    fs::create_dir(&repo).unwrap();
    git(&repo, &["init", "-q"]);
    let pass = || scan(Path::new("git"), &repo, &state, 1, 4096, 2).unwrap();
    let first = pass();
    if first["status"].as_str().unwrap().starts_with("unsupported") {
        assert!(
            std::env::var_os("STRATA_REQUIRE_NATIVE").is_none(),
            "{first}"
        );
        return;
    }
    let original = vec![0x53; 9 * 4096];
    fs::write(repo.join("asset"), &original).unwrap();
    git(&repo, &["add", "asset"]);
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
        &["worktree", "add", "-q", "--detach", peer.to_str().unwrap()],
    );
    let mut edited = original.clone();
    edited[0] ^= 0xff;
    fs::write(peer.join("asset"), &edited).unwrap();
    git(&peer, &["add", "asset"]);
    let mut accepted = 0;
    let mut drained = false;
    for _ in 0..18 {
        let report = pass();
        let partial = &report["partial"];
        let submitted = partial["bytes_submitted"].as_u64().unwrap();
        assert!(submitted + partial["comparison_read_bytes"].as_u64().unwrap() <= 4096);
        accepted += partial["bytes_accepted"].as_u64().unwrap();
        if report["limited"] == false {
            drained = true;
            break;
        }
    }
    assert!(drained, "one-block budget never drained");
    assert_eq!(accepted, 8 * 4096);
    assert_eq!(fs::read(peer.join("asset")).unwrap(), edited);
    let output = fs::OpenOptions::new()
        .write(true)
        .open(peer.join("asset"))
        .unwrap();
    output.write_all_at(&[1], 4096).unwrap();
    assert_eq!(fs::read(repo.join("asset")).unwrap(), original);
}
