use super::{scan, FiemapBuffer, FIEMAP_EXTENT_LAST, FIEMAP_EXTENT_SHARED, FIEMAP_IOCTL};
use rusqlite::Connection;
use std::{
    fs::{self, File},
    io::Write,
    os::{fd::AsRawFd, unix::fs::MetadataExt},
    path::Path,
    process::Command,
};

const ENCODED: u32 = 0x0000_0008;
const SLICE: u64 = 32 * 1024;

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

fn compressed(path: &Path, bytes: &[u8]) {
    let mut file = File::create(path).unwrap();
    assert_eq!(
        unsafe {
            libc::fsetxattr(
                file.as_raw_fd(),
                c"btrfs.compression".as_ptr(),
                b"zstd".as_ptr().cast(),
                b"zstd".len(),
                0,
            )
        },
        0,
        "{}",
        std::io::Error::last_os_error()
    );
    file.write_all(bytes).unwrap();
    file.sync_all().unwrap();
}

fn clone_range(source: &Path, source_offset: u64, length: u64, destination: &Path) {
    let source = File::open(source).unwrap();
    let dest = File::create(destination).unwrap();
    // struct file_clone_range from <linux/fs.h>.
    let range = [source.as_raw_fd() as u64, source_offset, length, 0];
    assert_eq!(
        unsafe { libc::ioctl(dest.as_raw_fd(), 0x4020_940d_u32 as _, range.as_ptr()) },
        0,
        "{}",
        std::io::Error::last_os_error()
    );
    dest.sync_all().unwrap();
}

fn extent(path: &Path) -> (u64, u64, u64, u32) {
    let file = File::open(path).unwrap();
    let mut request: FiemapBuffer = unsafe { std::mem::zeroed() };
    request.length = u64::MAX;
    request.extent_count = 2;
    assert_eq!(
        unsafe { libc::ioctl(file.as_raw_fd(), FIEMAP_IOCTL as _, &mut request) },
        0
    );
    assert_eq!(request.mapped_extents, 1);
    let extent = request.extents[0];
    assert_eq!(extent.logical, 0);
    assert_eq!(
        extent.flags & (ENCODED | FIEMAP_EXTENT_LAST),
        ENCODED | FIEMAP_EXTENT_LAST
    );
    (extent.logical, extent.physical, extent.length, extent.flags)
}

#[test]
fn btrfs_encoded_fiemap_cannot_distinguish_shared_slices() {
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
    let scan_once = || scan(Path::new("git"), &repo, &state, 1, SLICE, 2).unwrap();
    let initial = scan_once();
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

    let same = vec![b'S'; SLICE as usize];
    let changed = vec![b'E'; SLICE as usize];
    let mut backing_bytes = vec![b'A'; SLICE as usize];
    backing_bytes.extend(vec![b'B'; SLICE as usize]);
    let backing = base.path().join("backing");
    compressed(&backing, &backing_bytes);
    assert_eq!(extent(&backing).2, 2 * SLICE);

    for path in ["a-independent", "b-reflink", "c-edited"] {
        compressed(&repo.join(path), &same);
    }
    clone_range(&backing, 0, SLICE, &repo.join("d-slice"));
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
            "encoded",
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
    compressed(&linked.join("a-independent"), &same);
    clone_range(&repo.join("b-reflink"), 0, SLICE, &linked.join("b-reflink"));
    compressed(&linked.join("c-edited"), &changed);
    clone_range(&backing, SLICE, SLICE, &linked.join("d-slice"));

    let independent = || {
        (
            extent(&repo.join("a-independent")),
            extent(&linked.join("a-independent")),
        )
    };
    assert_ne!(independent().0 .1, independent().1 .1);
    assert_eq!(
        extent(&repo.join("b-reflink")),
        extent(&linked.join("b-reflink"))
    );
    let slice = extent(&repo.join("d-slice"));
    assert_eq!(slice, extent(&linked.join("d-slice")));
    assert_eq!(slice.3, ENCODED | FIEMAP_EXTENT_LAST | FIEMAP_EXTENT_SHARED);
    assert_ne!(
        fs::read(repo.join("d-slice")).unwrap(),
        fs::read(linked.join("d-slice")).unwrap()
    );
    eprintln!(
        "native collision: logical={}, length={}, flags={:#x}, equal backing address",
        slice.0, slice.2, slice.3
    );

    let allocated = || fs::metadata(linked.join("a-independent")).unwrap().blocks() * 512;
    let before_blocks = allocated();
    let drain = || {
        for accepted in [SLICE, SLICE, 0, 0] {
            let report = scan_once();
            eprintln!("{report}");
            assert_eq!(report["files_checked"], 1);
            assert_eq!(report["bytes_submitted"], SLICE);
            assert_eq!(report["bytes_accepted"], accepted);
            assert_eq!(report["bytes_skipped_mapped_shared"], 0);
        }
        assert_eq!(scan_once()["status"], "idle");
        assert_eq!(fs::read(linked.join("a-independent")).unwrap(), same);
        assert_eq!(fs::read(linked.join("b-reflink")).unwrap(), same);
        assert_eq!(fs::read(linked.join("c-edited")).unwrap(), changed);
        assert_eq!(
            fs::read(linked.join("d-slice")).unwrap(),
            backing_bytes[SLICE as usize..]
        );
    };

    drain();
    let (source_extent, destination_extent) = independent();
    assert_eq!(source_extent, destination_extent);
    assert_ne!(destination_extent.3 & FIEMAP_EXTENT_SHARED, 0);
    let database = fs::read_dir(state.join("strata-worktree-worker"))
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .find(|path| {
            path.extension()
                .is_some_and(|extension| extension == "sqlite3")
        })
        .unwrap();
    Connection::open(database)
        .unwrap()
        .execute("UPDATE last_refresh SET time=0", [])
        .unwrap();
    drain();
    eprintln!(
        "destination stat blocks in bytes: before={before_blocks}, after={}",
        allocated()
    );
}
