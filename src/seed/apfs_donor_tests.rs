use super::*;
use std::{
    fs::{self, OpenOptions},
    os::unix::fs::{symlink, PermissionsExt},
    path::PathBuf,
    process::Command,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Barrier,
    },
};
use tempfile::TempDir;

struct Pair {
    _temp: TempDir,
    repo: PathBuf,
    tree: PathBuf,
    probe: PathBuf,
    data: Vec<u8>,
}

impl Pair {
    fn new() -> Self {
        let base = std::env::var_os("READY_TEST_TMP")
            .or_else(|| std::env::var_os("HOME"))
            .unwrap();
        let temp = tempfile::tempdir_in(base).unwrap();
        let base = temp.path().canonicalize().unwrap();
        let repo = base.join("repo");
        let tree = base.join("tree");
        let probe = base.join("probe");
        for dir in [&repo, &tree, &probe] {
            fs::create_dir(dir).unwrap();
            root(dir).unwrap();
        }
        let data: Vec<_> = (0..131072).map(|i| (i % 251) as u8).collect();
        for dir in [&repo, &tree] {
            fs::create_dir(dir.join("nested")).unwrap();
            fs::write(dir.join("nested/file"), &data).unwrap();
        }
        Self {
            _temp: temp,
            repo,
            tree,
            probe,
            data,
        }
    }
    fn source(&self) -> PathBuf {
        self.repo.join("nested/file")
    }
    fn dest(&self) -> PathBuf {
        self.tree.join("nested/file")
    }
    fn run(&self) {
        share(
            &self.repo,
            &self.tree,
            &self.probe,
            b"100755 blob aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\tnested/file\0",
        )
        .unwrap();
    }
    fn prepare(&self, hook: impl Fn(&File)) -> Result<Staged> {
        self.prepare_with(hook, &provenance)
    }
    fn prepare_with(
        &self,
        hook: impl Fn(&File),
        reader: &impl Fn(&File) -> Result<Provenance>,
    ) -> Result<Staged> {
        let src = root(&self.repo)?;
        let tree = root(&self.tree)?;
        let dir = root(&self.probe)?;
        let mut budget = MAX_BYTES;
        prepare(
            &src,
            &tree,
            &dir,
            &[CString::new("nested")?, CString::new("file")?],
            stat(&src)?.st_dev,
            &mut budget,
            Instant::now() + Duration::from_secs(5),
            &hook,
            reader,
        )
    }
}

fn facts(file: &File) -> (libc::ino_t, u16, i64, i64, Vec<u8>) {
    let s = stat(file).unwrap();
    (
        s.st_ino,
        s.st_mode,
        s.st_ctime,
        s.st_ctime_nsec,
        attrs(file, TIMES).unwrap(),
    )
}

fn xattr(file: &Path, name: &CStr) {
    let fd = File::open(file).unwrap();
    assert_eq!(
        unsafe { libc::fsetxattr(fd.as_raw_fd(), name.as_ptr(), b"x".as_ptr().cast(), 1, 0, 0) },
        0
    );
    assert!(provenance(&fd).is_err());
}
fn acl(file: &Path) {
    assert!(Command::new("/bin/chmod")
        .args(["+a", "everyone allow read"])
        .arg(file)
        .status()
        .unwrap()
        .success());
    assert!(!no_acl(&File::open(file).unwrap()));
}

#[test]
fn clean_copy_restores_exact_mode_and_five_times_and_preserves_open_source() {
    for (old, git_mode) in [(0o600, 0o755), (0o755, 0o644)] {
        let f = Pair::new();
        fs::set_permissions(f.source(), fs::Permissions::from_mode(old)).unwrap();
        fs::set_permissions(f.dest(), fs::Permissions::from_mode(git_mode)).unwrap();
        let mut touch = Command::new("/usr/bin/touch");
        assert!(touch
            .args(["-t", "200103010101"])
            .arg(f.source())
            .status()
            .unwrap()
            .success());
        let source = OpenOptions::new()
            .read(true)
            .write(true)
            .open(f.source())
            .unwrap();
        let original = File::open(f.dest()).unwrap();
        let source_before = facts(&source);
        let dir = File::open(f.dest().parent().unwrap()).unwrap();
        let dir_before = attrs(&dir, TIMES).unwrap();
        let before = facts(&original);
        f.run();
        let installed = File::open(f.dest()).unwrap();
        let after = facts(&installed);
        assert_ne!(after.0, before.0);
        assert_ne!(after.0, source_before.0);
        assert_eq!(after.1, before.1);
        assert_eq!(after.4, before.4);
        assert_eq!(dir_before, attrs(&dir, TIMES).unwrap());
        assert_eq!(facts(&source), source_before);
        assert_eq!(fs::metadata(f.source()).unwrap().ino(), source_before.0);
        source.write_all_at(b"edit", 65536).unwrap();
        assert_eq!(fs::read(f.dest()).unwrap(), f.data);
        fs::write(f.dest(), b"seed-only").unwrap();
        let mut got = [0; 4];
        source.read_exact_at(&mut got, 65536).unwrap();
        assert_eq!(&got, b"edit");
        assert_eq!(fs::read_dir(&f.probe).unwrap().count(), 0);
    }
}

#[test]
fn dirty_last_byte_preserves_both_inodes_and_all_times() {
    let f = Pair::new();
    let mut dirty = f.data.clone();
    *dirty.last_mut().unwrap() ^= 1;
    fs::write(f.source(), &dirty).unwrap();
    let source = File::open(f.source()).unwrap();
    let oracle = File::open(f.dest()).unwrap();
    let a = facts(&source);
    let b = facts(&oracle);
    f.run();
    assert_eq!(a, facts(&source));
    assert_eq!(b, facts(&File::open(f.dest()).unwrap()));
    assert_eq!(fs::read(f.dest()).unwrap(), f.data);
    assert_eq!(fs::read(f.source()).unwrap(), dirty);
}

#[test]
fn rejects_file_or_cloned_metadata_that_git_did_not_materialize() {
    for which in ["donor", "candidate", "oracle"] {
        for change in [
            "xattr",
            "fork",
            "hidden",
            "acl",
            "hardlink",
            "group",
            "setuid",
            "immutable",
        ] {
            let f = Pair::new();
            let oracle = File::open(f.dest()).unwrap().metadata().unwrap().ino();
            let apply = |p: &Path| {
                let name = CString::new(p.as_os_str().as_bytes()).unwrap();
                match change {
                    "xattr" => xattr(p, c"com.example.test"),
                    "fork" => xattr(p, c"com.apple.ResourceFork"),
                    "acl" => acl(p),
                    "hidden" | "immutable" => check(unsafe {
                        libc::chflags(
                            name.as_ptr(),
                            if change == "immutable" {
                                libc::UF_IMMUTABLE
                            } else {
                                libc::UF_HIDDEN
                            },
                        )
                    })
                    .unwrap(),
                    "hardlink" => fs::hard_link(p, f.probe.join("link")).unwrap(),
                    "group" => {
                        // Use a supplementary group the current user belongs to.
                        let id = Command::new("/usr/bin/id").arg("-G").output().unwrap();
                        let gid = String::from_utf8(id.stdout)
                            .unwrap()
                            .split_whitespace()
                            .filter_map(|s| s.parse::<u32>().ok())
                            .find(|g| *g != unsafe { libc::getegid() });
                        if let Some(gid) = gid {
                            check(unsafe { libc::chown(name.as_ptr(), u32::MAX, gid) }).unwrap();
                        } else {
                            fs::set_permissions(p, fs::Permissions::from_mode(0o666)).unwrap();
                        }
                    }
                    _ => fs::set_permissions(p, fs::Permissions::from_mode(0o4755)).unwrap(),
                }
            };
            let path = match which {
                "candidate" => f.probe.join("candidate"),
                "oracle" => f.dest(),
                _ => f.source(),
            };
            if which != "candidate" {
                apply(&path);
            }
            let result = f.prepare(|_| {
                if which == "candidate" {
                    apply(&path);
                }
            });
            assert!(result.is_err(), "{which} {change}");
            assert_eq!(fs::metadata(f.dest()).unwrap().ino(), oracle);
            assert_eq!(fs::read(f.dest()).unwrap(), f.data);
            if change == "immutable" {
                let c = CString::new(path.as_os_str().as_bytes()).unwrap();
                check(unsafe { libc::chflags(c.as_ptr(), 0) }).unwrap();
            }
        }
    }
}

#[test]
fn rejects_symlink_components_leaf_fifos_and_untrusted_parents() {
    for (base, change) in [
        ("source", "dir-link"),
        ("private", "dir-link"),
        ("source", "leaf-link"),
        ("source", "fifo"),
        ("source", "writable-dir"),
    ] {
        let f = Pair::new();
        let root = if base == "source" { &f.repo } else { &f.tree };
        let path = root.join("nested/file");
        let other = f._temp.path().join("outside");
        let before = fs::metadata(f.dest()).unwrap().ino();
        match change {
            "dir-link" => {
                fs::rename(root.join("nested"), &other).unwrap();
                symlink(&other, root.join("nested")).unwrap();
            }
            "leaf-link" => {
                fs::rename(&path, &other).unwrap();
                symlink(&other, &path).unwrap();
            }
            "fifo" => {
                fs::remove_file(&path).unwrap();
                let p = CString::new(path.as_os_str().as_bytes()).unwrap();
                check(unsafe { libc::mkfifo(p.as_ptr(), 0o600) }).unwrap();
            }
            _ => {
                fs::set_permissions(root.join("nested"), fs::Permissions::from_mode(0o777)).unwrap()
            }
        }
        f.run();
        assert_eq!(fs::metadata(f.dest()).unwrap().ino(), before);
        assert_eq!(fs::read(f.dest()).unwrap(), f.data);
    }
}

#[test]
fn concurrent_and_post_clone_writes_never_change_the_oracle() {
    let f = Pair::new();
    let fd = OpenOptions::new().write(true).open(f.source()).unwrap();
    let ino = fd.metadata().unwrap().ino();
    // Deterministically mutate the still-open original after the kernel returns.
    let result = f.prepare(|_| fd.write_all_at(b"dirty", 0).unwrap());
    assert!(result.is_err());
    assert_eq!(fs::read(f.dest()).unwrap(), f.data);
    fs::remove_file(f.probe.join("candidate")).unwrap();
    let stop = Arc::new(AtomicBool::new(false));
    let barrier = Arc::new(Barrier::new(2));
    let ready = barrier.clone();
    let done = stop.clone();
    let worker = std::thread::spawn(move || {
        let bytes = [0xa5; 8192];
        fd.write_all_at(&bytes, 32768).unwrap();
        ready.wait();
        while !done.load(Ordering::Relaxed) {
            fd.write_all_at(&bytes, 32768).unwrap();
        }
    });
    barrier.wait();
    let previous = fs::metadata(f.dest()).unwrap().ino();
    f.run();
    stop.store(true, Ordering::Relaxed);
    worker.join().unwrap();
    assert_eq!(fs::metadata(f.dest()).unwrap().ino(), previous);
    assert_eq!(fs::metadata(f.source()).unwrap().ino(), ino);
    assert_eq!(fs::read(f.dest()).unwrap(), f.data);
}

#[test]
fn replacing_the_donor_name_after_snapshot_preserves_outside_data() {
    let f = Pair::new();
    let outside = f._temp.path().join("outside");
    fs::write(&outside, b"outside").unwrap();
    let handle = File::open(f.source()).unwrap();
    let ino = handle.metadata().unwrap().ino();
    let _ = f.prepare(|_| {
        fs::rename(f.source(), f.repo.join("saved")).unwrap();
        symlink(&outside, f.source()).unwrap();
    });
    assert_eq!(fs::read(&outside).unwrap(), b"outside");
    assert_eq!(fs::metadata(f.repo.join("saved")).unwrap().ino(), ino);
    assert_eq!(fs::read(f.dest()).unwrap(), f.data);
}

#[test]
fn wrong_owner_and_budget_cannot_qualify() {
    let f = Pair::new();
    let source = File::open(f.source()).unwrap();
    let mut s = stat(&source).unwrap();
    s.st_uid = s.st_uid.wrapping_add(1);
    assert!(!plain(&source, &s, s.st_dev));
    let dir = root(&f.repo).unwrap();
    let tree = root(&f.tree).unwrap();
    let probe = root(&f.probe).unwrap();
    let path = [
        CString::new("nested").unwrap(),
        CString::new("file").unwrap(),
    ];
    let mut rem = 4096;
    let r = prepare(
        &dir,
        &tree,
        &probe,
        &path,
        s.st_dev,
        &mut rem,
        Instant::now() + TIME,
        &|_| panic!("unexpected clone"),
        &provenance,
    );
    assert!(r.is_err());
    assert_eq!(rem, 4096);
}

#[test]
fn post_clone_byte_mismatch_and_post_swap_failure_keep_git_inode() {
    let f = Pair::new();
    let want = facts(&File::open(f.dest()).unwrap());
    let guard = File::open(f.dest().parent().unwrap()).unwrap();
    let dir_times = attrs(&guard, TIMES).unwrap();
    assert!(f
        .prepare(|_| {
            let candidate = OpenOptions::new()
                .write(true)
                .open(f.probe.join("candidate"))
                .unwrap();
            candidate
                .write_all_at(&[0xff], f.data.len() as u64 - 1)
                .unwrap();
        })
        .is_err());
    for name in ["candidate", "reference"] {
        fs::remove_file(f.probe.join(name)).unwrap();
    }
    let mut staged = f.prepare(|_| {}).unwrap();
    staged.mode ^= 1; // Force post-swap verification to fail.
    assert!(!install(staged, &root(&f.probe).unwrap(), c"file", &provenance).unwrap());
    let got = facts(&File::open(f.dest()).unwrap());
    assert_eq!((got.0, got.1, got.4), (want.0, want.1, want.4));
    assert_eq!(attrs(&guard, TIMES).unwrap(), dir_times);
    assert_eq!(fs::read(f.dest()).unwrap(), f.data);
}

#[test]
fn actual_foreign_owner_is_rejected_as_input() {
    if unsafe { libc::geteuid() } == 0 {
        return;
    }
    let bin = File::open("/bin").unwrap();
    assert_eq!(fs::metadata("/bin/ls").unwrap().uid(), 0);
    assert!(input(&bin, c"ls").is_err());
}

#[test]
#[ignore = "requires a real decmpfs resource-fork fixture, set APFS_COMPRESSED_FIXTURE"]
fn hidden_compression_and_resource_fork_are_rejected_even_on_the_private_clone() {
    let sample = PathBuf::from(std::env::var_os("APFS_COMPRESSED_FIXTURE").unwrap());
    let f = Pair::new();
    // ditto preserves the native compression representation on APFS.
    fs::remove_file(f.source()).unwrap();
    assert!(Command::new("/usr/bin/ditto")
        .arg("--preserveHFSCompression")
        .arg(&sample)
        .arg(f.source())
        .status()
        .unwrap()
        .success());
    let bytes = fs::read(&sample).unwrap();
    assert_eq!(fs::read(f.source()).unwrap(), bytes);
    fs::write(f.dest(), &bytes).unwrap();
    let donor = File::open(f.source()).unwrap();
    let dir = root(&f.probe).unwrap();
    let copy = clone_into(&donor, &dir, c"compress-test").unwrap();
    for file in [&donor, &copy] {
        let fd = file.as_raw_fd();
        let mut visible = [0u8; 256];
        let length = unsafe { libc::flistxattr(fd, visible.as_mut_ptr().cast(), visible.len(), 0) };
        assert!(length >= 0 && (length as usize) <= visible.len());
        assert!(visible[..length as usize]
            .split(|byte| *byte == 0)
            .all(|name| !matches!(name, b"com.apple.decmpfs" | b"com.apple.ResourceFork")));
        assert_ne!(stat(file).unwrap().st_flags & libc::UF_COMPRESSED, 0);
        for name in [c"com.apple.ResourceFork", c"com.apple.decmpfs"] {
            assert!(
                unsafe {
                    libc::fgetxattr(
                        fd,
                        name.as_ptr(),
                        ptr::null_mut(),
                        0,
                        0,
                        libc::XATTR_SHOWCOMPRESSION,
                    )
                } > 0
            );
        }
        assert!(provenance(file).is_err());
    }
    let ino = fs::metadata(f.dest()).unwrap().ino();
    f.run();
    assert_eq!(fs::metadata(f.dest()).unwrap().ino(), ino);
    assert_eq!(fs::read(f.dest()).unwrap(), bytes);
}

#[test]
fn matching_provenance_can_publish_and_a_post_swap_read_failure_rolls_back() {
    for fail_after_swap in [false, true] {
        let pair = Pair::new();
        let oracle = File::open(pair.dest()).unwrap().metadata().unwrap().ino();
        let scratch = root(&pair.probe).unwrap();
        let matching = |_: &File| Ok(Some(vec![3, 1, 4]));
        let staged = pair.prepare_with(|_| {}, &matching).unwrap();
        let candidate = staged.clone.metadata().unwrap().ino();
        let installed_reader = |file: &File| {
            if fail_after_swap && file.metadata()?.ino() == candidate {
                anyhow::bail!("simulated unreadable installed provenance");
            }
            matching(file)
        };
        assert_eq!(
            install(staged, &scratch, c"file", &installed_reader).unwrap(),
            !fail_after_swap
        );
        let expected = if fail_after_swap { oracle } else { candidate };
        assert_eq!(fs::metadata(pair.dest()).unwrap().ino(), expected);
        assert_eq!(fs::read(pair.dest()).unwrap(), pair.data);
    }
}

#[test]
fn unequal_asymmetric_mutated_and_unreadable_provenance_never_replaces_git() {
    for outcome in [
        "different",
        "absent",
        "changed",
        "unreadable",
        "clone mismatch",
    ] {
        let pair = Pair::new();
        let inode = |path| fs::metadata(path).unwrap().ino();
        let oracle = inode(pair.dest());
        let source = inode(pair.source());
        let cloned = AtomicBool::new(false);
        let result = pair.prepare_with(|_| cloned.store(true, Ordering::Relaxed), &|file| {
            let current = file.metadata()?.ino();
            if current == source {
                return match outcome {
                    "different" => Ok(Some(vec![8])),
                    "absent" => Ok(None),
                    "unreadable" => anyhow::bail!("simulated unreadable donor"),
                    "changed" if cloned.load(Ordering::Relaxed) => Ok(Some(vec![8])),
                    _ => Ok(Some(vec![7])),
                };
            }
            if outcome == "clone mismatch" && current != oracle {
                return Ok(Some(vec![8]));
            }
            Ok(Some(vec![7]))
        });
        assert!(result.is_err(), "{outcome}");
        assert_eq!(inode(pair.dest()), oracle);
        assert_eq!(fs::read(pair.dest()).unwrap(), pair.data);
    }
}
