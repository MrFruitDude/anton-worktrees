// Research client for Git's macOS built-in monitor. The token precedes a
// separate content proof. Obtaining it alone never marks a file as clean.
use std::env;
use std::fs;
use std::io::{self, Read, Write};
use std::os::unix::fs::{FileTypeExt, MetadataExt};
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::time::Duration;

extern "C" {
    fn geteuid() -> u32;
}
#[cfg(target_os = "macos")]
extern "C" {
    fn getpeereid(socket: i32, uid: *mut u32, gid: *mut u32) -> i32;
}

fn invalid() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        "unrecognized Git file monitor response",
    )
}

fn response(reader: &mut impl Read) -> io::Result<Vec<u8>> {
    let mut payload = Vec::new();
    // Git currently sends the token and "/" in separate pkt-lines. Accept
    // packet splits, but bound both the number of reads and total allocation.
    for _ in 0..8 {
        let mut header = [0u8; 4];
        reader.read_exact(&mut header)?;
        if header == *b"0000" {
            let token = payload.strip_suffix(b"\0/\0").ok_or_else(invalid)?;
            let text = std::str::from_utf8(token).map_err(|_| invalid())?;
            let mut fields = text.split(':');
            let prefix = fields.next();
            let id = fields.next().unwrap_or_default();
            let serial = fields.next().unwrap_or_default();
            if prefix != Some("builtin")
                || id.is_empty()
                || !id
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
                || serial.is_empty()
                || !serial.bytes().all(|b| b.is_ascii_digit())
                || serial.parse::<u64>().is_err()
                || fields.next().is_some()
            {
                return Err(invalid());
            }
            return Ok(token.to_vec());
        }
        if !header.iter().all(u8::is_ascii_hexdigit) {
            return Err(invalid());
        }
        let len = usize::from_str_radix(std::str::from_utf8(&header).map_err(|_| invalid())?, 16)
            .map_err(|_| invalid())?;
        if len <= 4 || len - 4 > 512 - payload.len() {
            return Err(invalid());
        }
        let start = payload.len();
        payload.resize(start + len - 4, 0);
        reader.read_exact(&mut payload[start..])?;
    }
    Err(invalid())
}

fn extension(token: &[u8]) -> Vec<u8> {
    // v2, NUL-terminated opaque token, serialized empty EWAH bitmap. The
    // private seed index retains blank stat fields if Git invalidates it.
    let mut out = Vec::new();
    out.extend_from_slice(b"FSMN");
    out.extend_from_slice(&((4 + token.len() + 1 + 24) as u32).to_be_bytes());
    out.extend_from_slice(&2u32.to_be_bytes());
    out.extend_from_slice(token);
    out.push(0);
    for word in [20u32, 0, 1, 0, 0, 0] {
        out.extend_from_slice(&word.to_be_bytes());
    }
    out
}

fn query(admin: &Path) -> io::Result<Vec<u8>> {
    if !admin.is_absolute() {
        return Err(invalid());
    }
    // Dedicated process. Relative connect avoids the sockaddr_un path limit
    // for deeply nested linked-worktree admin directories.
    env::set_current_dir(admin)?;
    let socket = Path::new("fsmonitor--daemon.ipc");
    let meta = fs::symlink_metadata(socket)?;
    let uid = unsafe { geteuid() };
    if !meta.file_type().is_socket() || meta.uid() != uid {
        return Err(invalid());
    }
    let mut peer = UnixStream::connect(socket)?;
    #[cfg(target_os = "macos")]
    {
        use std::os::fd::AsRawFd;
        let (mut peer_uid, mut peer_gid) = (0, 0);
        if unsafe { getpeereid(peer.as_raw_fd(), &mut peer_uid, &mut peer_gid) } != 0
            || peer_uid != uid
        {
            return Err(invalid());
        }
    }
    peer.set_read_timeout(Some(Duration::from_secs(2)))?;
    peer.set_write_timeout(Some(Duration::from_secs(2)))?;
    // A numeric initial cursor requests Git's cookie barrier and a complete
    // invalidation. This is a read-only query; it does not flush the daemon.
    peer.write_all(b"00050")?;
    peer.write_all(b"0000")?;
    Ok(extension(&response(&mut peer)?))
}

fn main() -> io::Result<()> {
    let mut args = env::args_os().skip(1);
    let admin = args.next().ok_or_else(invalid)?;
    if args.next().is_some() {
        return Err(invalid());
    }
    io::stdout().write_all(&query(Path::new(&admin))?)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn pkt(data: &[u8]) -> Vec<u8> {
        [format!("{:04x}", 4 + data.len()).as_bytes(), data].concat()
    }
    #[test]
    fn git_frame_and_empty_bitmap() {
        let token = b"builtin:0.123.20261129T150000.123456Z:2";
        let bytes = [pkt(token), pkt(b"\0"), pkt(b"/\0"), b"0000".to_vec()].concat();
        let found = response(&mut bytes.as_slice()).unwrap();
        assert_eq!(found, token);
        let out = extension(&found);
        assert_eq!(&out[..4], b"FSMN");
        assert_eq!(
            u32::from_be_bytes(out[4..8].try_into().unwrap()) as usize,
            out.len() - 8
        );
        assert_eq!(
            &out[12 + token.len()..],
            &[0, 0, 0, 0, 20, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
        );
    }
    #[test]
    fn incomplete_or_unsupported_replies_never_issue_a_token() {
        for payload in [
            b"".as_slice(),
            b"garbage\0/\0",
            b"builtin:a:1\0x\0",
            b"builtin:x::0\0/\0",
            b"builtin:x:1\0/\0another\0",
            b"builtin:x:+1\0/\0",
        ] {
            let data = [pkt(payload), b"0000".to_vec()].concat();
            assert!(response(&mut data.as_slice()).is_err());
        }
        for data in [
            b"ffff".as_slice(),
            b"0001",
            b"0006xx",
            b"zzzz",
            b"0004",
            b"00",
        ] {
            assert!(response(&mut &data[..]).is_err());
        }
    }
}
