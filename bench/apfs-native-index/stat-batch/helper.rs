use std::io::{self, Read};
use std::os::unix::fs::MetadataExt;
use std::path::PathBuf;
fn main() {
    let root = std::env::args_os().nth(1).expect("root");
    let root = PathBuf::from(root);
    let mut input = Vec::new();
    io::stdin().read_to_end(&mut input).expect("stdin");
    if input.last() != Some(&0) {
        eprintln!("unterminated path input");
        std::process::exit(2);
    }
    let mut rows = Vec::new();
    for bytes in input.split(|b| *b == 0).filter(|p| !p.is_empty()) {
        let name = match std::str::from_utf8(bytes) {
            Ok(v) => v,
            Err(_) => {
                rows.push("UNSUPPORTED".to_owned());
                continue;
            }
        };
        if name.starts_with('/') || name.split('/').any(|part| part == "..") {
            rows.push("UNSUPPORTED".to_owned());
            continue;
        }
        match std::fs::symlink_metadata(root.join(name)) {
            Ok(m) => {
                let mode = m.mode();
                let kind = match mode & 0o170000 {
                    0o100000 => {
                        if mode & 0o111 != 0 {
                            "executable"
                        } else {
                            "file"
                        }
                    }
                    0o120000 => "symlink",
                    0o040000 => "directory",
                    _ => "other",
                };
                let c = m.ctime() as i128 * 1_000_000_000 + m.ctime_nsec() as i128;
                let t = m.mtime() as i128 * 1_000_000_000 + m.mtime_nsec() as i128;
                rows.push(format!(
                    "{},{},{},{},{},{},{},{},{},{}",
                    ((c / 1_000_000_000) & 0xffff_ffff) as u32,
                    c % 1_000_000_000,
                    ((t / 1_000_000_000) & 0xffff_ffff) as u32,
                    t % 1_000_000_000,
                    m.dev() as u32,
                    m.ino() as u32,
                    m.uid() as u32,
                    m.gid() as u32,
                    m.size() as u32,
                    kind
                ));
            }
            Err(e) if e.raw_os_error() == Some(2) => rows.push("MISSING".to_owned()),
            Err(e) => rows.push(format!("ERROR:{}", e.raw_os_error().unwrap_or(-1))),
        }
    }
    print!("{}", rows.join("\n"));
}
