use std::ffi::OsStr;
use std::fs;
use std::os::unix::fs::{symlink, PermissionsExt};
use std::path::Path;
use std::process::{Command, Output};

fn cli<I, S>(cwd: &Path, args: I) -> Output
where
    I: IntoIterator<Item = S>,
    S: AsRef<OsStr>,
{
    Command::new(env!("CARGO_BIN_EXE_anton-archive"))
        .args(args)
        .current_dir(cwd)
        .output()
        .unwrap()
}
fn ok(result: Output) -> Vec<u8> {
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    result.stdout
}

#[test]
fn directory_capture_and_verified_private_extraction() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path();
    for tree in ["first", "second"] {
        fs::create_dir_all(home.join(tree).join("nested")).unwrap();
        fs::write(home.join(tree).join("nested/with spaces"), b"hello world").unwrap();
        fs::write(home.join(tree).join("empty"), []).unwrap();
    }
    ok(cli(home, ["create", "saved", "first", "second"]));
    let check = ok(cli(home, ["check", "saved"]));
    assert_eq!(ok(cli(home, ["check", "saved", "--cache"])), check);
    let check: serde_json::Value = serde_json::from_slice(&check).unwrap();
    assert_eq!(check["files_verified"], 4);
    assert_eq!(check["recipes_verified"], 2);
    assert_eq!(
        String::from_utf8(ok(cli(home, ["list", "saved"])))
            .unwrap()
            .lines()
            .count(),
        4
    );
    ok(cli(
        home,
        ["extract", "saved", "tree-01/nested/with spaces", "result"],
    ));
    assert_eq!(fs::read(home.join("result")).unwrap(), b"hello world");
    assert_eq!(
        fs::metadata(home.join("result"))
            .unwrap()
            .permissions()
            .mode()
            & 0o077,
        0
    );
    ok(cli(home, ["extract", "saved", "tree-01/empty", "zero"]));
    assert_eq!(fs::metadata(home.join("zero")).unwrap().len(), 0);
    assert!(!cli(home, ["extract", "saved", "tree-00/empty", "result"])
        .status
        .success());
    assert_eq!(fs::read(home.join("result")).unwrap(), b"hello world");
    assert!(!cli(home, ["create", "saved", "first"]).status.success());
    assert!(!cli(home, ["extract", "saved", "absent", "missing"])
        .status
        .success());
    assert!(!home.join("missing").exists());
    let mut saved = fs::read(home.join("saved")).unwrap();
    saved[0] ^= 1;
    fs::write(home.join("corrupt"), saved).unwrap();
    let plain_error = cli(home, ["check", "corrupt"]);
    let cached_error = cli(home, ["check", "corrupt", "--cache"]);
    assert!(!plain_error.status.success() && !cached_error.status.success());
    assert_eq!(plain_error.stderr, cached_error.stderr);
    assert!(!cli(
        home,
        [
            "extract",
            "corrupt",
            "tree-00/nested/with spaces",
            "invalid"
        ]
    )
    .status
    .success());
    assert!(!home.join("invalid").exists());
}
#[test]
fn refuses_links_and_preserves_destinations() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path();
    fs::create_dir(home.join("input")).unwrap();
    fs::write(home.join("source"), b"initial").unwrap();
    symlink("../source", home.join("input/link")).unwrap();
    assert!(!cli(home, ["create", "archive", "input"]).status.success());
    assert!(!home.join("archive").exists());
    fs::remove_file(home.join("input/link")).unwrap();
    fs::write(home.join("input/file"), b"payload").unwrap();
    symlink("input", home.join("alias")).unwrap();
    assert!(!cli(home, ["create", "archive", "alias"]).status.success());
    ok(cli(home, ["create", "archive", "input"]));
    symlink("missing", home.join("dest")).unwrap();
    assert!(!cli(home, ["extract", "archive", "tree-00/file", "dest"])
        .status
        .success());
    assert!(!home.join("missing").exists());
    assert_eq!(fs::read(home.join("source")).unwrap(), b"initial");
}

#[test]
fn extracts_frozen_depth_two_archive() {
    use sha2::{Digest, Sha256};
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path();
    // Produced by the earlier fixed-chunk V5 encoder, independently of this CLI.
    fs::write(home.join("v5"), include_bytes!("data/depth-two.anton")).unwrap();
    assert_eq!(
        ok(cli(home, ["check", "v5", "--cache"])),
        ok(cli(home, ["check", "v5"]))
    );
    ok(cli(home, ["extract", "v5", "tree-00/sample", "sample"]));
    let payload = fs::read(home.join("sample")).unwrap();
    assert_eq!(payload.len(), 12288);
    assert_eq!(
        format!("{:x}", Sha256::digest(payload)),
        "3ac7360e24402e5e21bc4c6c94d9bf5b468e340561deaf96088b584f80628f0b"
    );
    let mut corrupted = fs::read(home.join("v5")).unwrap();
    corrupted[0] ^= 1;
    fs::write(home.join("damaged-v5"), corrupted).unwrap();
    let plain_error = cli(home, ["check", "damaged-v5"]);
    let cached_error = cli(home, ["check", "damaged-v5", "--cache"]);
    assert!(!plain_error.status.success() && !cached_error.status.success());
    assert_eq!(plain_error.stderr, cached_error.stderr);
}

#[test]
fn rejects_ambiguous_archive_paths() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path();
    fs::create_dir(home.join("input")).unwrap();
    for name in ["first", "other"] {
        fs::write(home.join("input").join(name), b"same bytes").unwrap();
    }
    ok(cli(home, ["create", "archive", "input"]));
    let mut data = fs::read(home.join("archive")).unwrap();
    let pos = data
        .windows(13)
        .position(|p| p == b"tree-00/other")
        .unwrap();
    data[pos..pos + 13].copy_from_slice(b"tree-00/first");
    fs::write(home.join("ambiguous"), data).unwrap();
    let plain_error = cli(home, ["check", "ambiguous"]);
    let cached_error = cli(home, ["check", "ambiguous", "--cache"]);
    assert!(!plain_error.status.success() && !cached_error.status.success());
    assert_eq!(plain_error.stderr, cached_error.stderr);
    assert!(!cli(home, ["list", "ambiguous"]).status.success());
}

#[test]
fn cache_is_only_a_trailing_check_option() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path();
    fs::create_dir(home.join("input")).unwrap();
    fs::write(home.join("input/repeated"), vec![b'a'; 64 << 10]).unwrap();
    ok(cli(home, ["create", "--cache", "input"]));
    assert!(fs::read(home.join("--cache"))
        .unwrap()
        .ends_with(b"ANTLAB03"));
    assert_eq!(
        ok(cli(home, ["check", "./--cache", "--cache"])),
        ok(cli(home, ["check", "./--cache"]))
    );
    for args in [
        &["check", "--cache"][..],
        &["check", "--cache", "./--cache"],
        &["check", "./--cache", "--bogus"],
        &["check", "./--cache", "--cache", "--cache"],
        &[
            "extract",
            "./--cache",
            "tree-00/repeated",
            "output",
            "--cache",
        ],
    ] {
        let result = cli(home, args);
        assert!(!result.status.success());
        assert!(String::from_utf8_lossy(&result.stderr).contains("incorrect arguments"));
    }
}
