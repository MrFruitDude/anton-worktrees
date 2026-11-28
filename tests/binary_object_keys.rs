#![cfg(target_os = "linux")]

use rusqlite::Connection;
use std::{
    fs,
    path::{Path, PathBuf},
    process::Command,
};
use strata_worktrees::linux_worker::scan;

fn git(repo: &Path, args: &[&str]) -> Vec<u8> {
    let output = Command::new("git")
        .arg("-C")
        .arg(repo)
        .args(args)
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "git {:?}: {}",
        args,
        String::from_utf8_lossy(&output.stderr)
    );
    output.stdout
}

fn database(state: &Path) -> PathBuf {
    fs::read_dir(state.join("strata-worktree-worker"))
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .find(|path| {
            path.file_name()
                .unwrap()
                .to_string_lossy()
                .ends_with("-v5.sqlite3")
        })
        .unwrap()
}

#[test]
fn v5_packs_sha1_and_sha256_without_changing_sparse_or_exact_sharing() {
    let scratch = std::env::var_os("READY_TEST_TMP")
        .or_else(|| std::env::var_os("HOME"))
        .map(PathBuf::from)
        .unwrap();
    let mount = Command::new("findmnt")
        .args(["-n", "-o", "FSTYPE", "-T"])
        .arg(&scratch)
        .output()
        .unwrap();
    assert!(mount.status.success());
    if String::from_utf8_lossy(&mount.stdout).trim() != "btrfs" {
        eprintln!("Skipping v5 integration check outside Btrfs");
        return;
    }

    let base = tempfile::tempdir_in(scratch).unwrap();
    for format in ["sha1", "sha256"] {
        let repo = base.path().join(format!("repo-{format}"));
        let linked = base.path().join(format!("linked-{format}"));
        let state = base.path().join(format!("state-{format}"));
        let legacy_state = base.path().join(format!("legacy-state-{format}"));
        fs::create_dir(&repo).unwrap();
        let init = if format == "sha1" {
            vec!["init", "-q", "-b", "main"]
        } else {
            vec!["init", "-q", "-b", "main", "--object-format=sha256"]
        };
        git(&repo, &init);
        git(&repo, &["config", "extensions.worktreeConfig", "true"]);
        fs::create_dir(repo.join("included")).unwrap();
        fs::create_dir(repo.join("excluded")).unwrap();
        let payload = vec![b'K'; 256 * 1024];
        fs::write(repo.join("included/shared.bin"), &payload).unwrap();
        fs::write(repo.join("excluded/hidden.bin"), b"sparse control").unwrap();
        git(&repo, &["add", "."]);
        git(
            &repo,
            &[
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "-qm",
                "base",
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
            &["sparse-checkout", "init", "--cone", "--sparse-index"],
        );
        git(&linked, &["sparse-checkout", "set", "included"]);
        let sparse_listing = git(&linked, &["ls-files", "-t", "--stage", "--sparse"]);
        assert!(sparse_listing
            .split(|byte| *byte == b'\n')
            .any(|row| row.starts_with(b"S 040000 ")));

        // Enabling the experiment over a populated v4 database must keep the
        // existing writer and bytes, rather than forking state into v5.
        std::env::remove_var("ANTON_EXPERIMENTAL_BINARY_OBJECT_KEYS");
        scan(
            Path::new("git"),
            &repo,
            &legacy_state,
            4096,
            64 * 1024 * 1024,
            16,
        )
        .unwrap();
        let legacy_db = fs::read_dir(legacy_state.join("strata-worktree-worker"))
            .unwrap()
            .map(|entry| entry.unwrap().path())
            .find(|path| {
                path.file_name()
                    .unwrap()
                    .to_string_lossy()
                    .ends_with("-v4.sqlite3")
            })
            .unwrap();
        let legacy_hash = fs::read(&legacy_db).unwrap();
        std::env::set_var("ANTON_EXPERIMENTAL_BINARY_OBJECT_KEYS", "0");
        scan(
            Path::new("git"),
            &repo,
            &legacy_state,
            4096,
            64 * 1024 * 1024,
            16,
        )
        .unwrap();
        assert_eq!(fs::read(&legacy_db).unwrap(), legacy_hash);
        assert_eq!(
            fs::read_dir(legacy_state.join("strata-worktree-worker"))
                .unwrap()
                .filter_map(Result::ok)
                .filter(|entry| entry.file_name().to_string_lossy().ends_with("-v5.sqlite3"))
                .count(),
            0
        );
        std::env::set_var("ANTON_EXPERIMENTAL_BINARY_OBJECT_KEYS", "1");
        scan(
            Path::new("git"),
            &repo,
            &legacy_state,
            4096,
            64 * 1024 * 1024,
            16,
        )
        .unwrap();
        assert!(!legacy_state
            .join("strata-worktree-worker")
            .join(
                legacy_db
                    .file_name()
                    .unwrap()
                    .to_string_lossy()
                    .replace("v4", "v5")
            )
            .exists());
        assert_eq!(fs::read(&legacy_db).unwrap(), legacy_hash);

        // V4 above already shared the original file. Provide a newly written
        // inode so V5 must compare independent extents on plain Btrfs too.
        let tracked = linked.join("included/shared.bin");
        let replacement = linked.join("included/fresh-copy");
        fs::write(&replacement, &payload).unwrap();
        fs::File::open(&replacement).unwrap().sync_all().unwrap();
        fs::rename(&replacement, &tracked).unwrap();

        std::env::set_var("ANTON_EXPERIMENTAL_BINARY_OBJECT_KEYS", "1");
        let report = scan(Path::new("git"), &repo, &state, 4096, 64 * 1024 * 1024, 16).unwrap();
        assert_eq!(report["status"], "complete", "{report}");
        assert!(
            report["bytes_accepted"].as_u64().unwrap() >= payload.len() as u64,
            "{report}"
        );
        assert_eq!(git(&repo, &["status", "--porcelain"]), b"");
        assert_eq!(git(&linked, &["status", "--porcelain"]), b"");
        assert!(!linked.join("excluded/hidden.bin").exists());

        let db_path = database(&state);
        let db = Connection::open_with_flags(&db_path, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)
            .unwrap();
        assert_eq!(
            db.query_row("PRAGMA user_version", [], |row| row.get::<_, i64>(0))
                .unwrap(),
            5
        );
        let width: i64 = db
            .query_row("SELECT length(blob) FROM files LIMIT 1", [], |row| {
                row.get(0)
            })
            .unwrap();
        assert_eq!(width, if format == "sha1" { 20 } else { 32 });
        let object = String::from_utf8(git(&repo, &["rev-parse", "HEAD:included/shared.bin"]))
            .unwrap()
            .trim()
            .to_owned();
        let stored: String = db
            .query_row(
                "SELECT lower(hex(blob)) FROM files WHERE blob=? LIMIT 1",
                [hex_to_bytes(&object)],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(stored, object);
        let excluded_in_linked: bool = db
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM files f JOIN path_names p ON p.id=f.path WHERE p.name=? AND f.root<>X'')",
                [b"excluded/hidden.bin".as_slice()],
                |row| row.get(0),
            )
            .unwrap();
        assert!(!excluded_in_linked);
    }
}

fn hex_to_bytes(value: &str) -> Vec<u8> {
    let (pairs, remainder) = value.as_bytes().as_chunks::<2>();
    assert!(remainder.is_empty());
    pairs
        .iter()
        .map(|pair| {
            let digit = |byte: u8| match byte {
                b'0'..=b'9' => byte - b'0',
                b'a'..=b'f' => byte - b'a' + 10,
                _ => panic!("unexpected Git object ID character"),
            };
            digit(pair[0]) * 16 + digit(pair[1])
        })
        .collect()
}
