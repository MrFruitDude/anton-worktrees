use adler2::Adler32;
use anyhow::{bail, ensure, Context, Result};
use flate2::{Compress, Compression, FlushCompress, Status};
use sha1::{Digest, Sha1};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, BufReader, Read, Write},
    os::{
        fd::AsRawFd,
        unix::fs::{FileExt, PermissionsExt},
    },
    path::{Path, PathBuf},
};

const PAGE: usize = 4096;
const STRIPE: usize = 64 * 1024;
const STORED: &[u8; 5] = &[0, 0, 0, 255, 255];
// An empty fixed block followed by an empty stored block returning to a byte boundary.
const FIXED_STORED: &[u8; 6] = &[2, 0, 0, 0, 255, 255];

#[derive(Debug)]
struct LayoutDeclined(&'static str);

impl std::fmt::Display for LayoutDeclined {
    fn fmt(&self, output: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(output, "{}", self.0)
    }
}
impl std::error::Error for LayoutDeclined {}

#[cfg(target_os = "macos")]
fn clone(source: &File, stage: &Path) -> Result<()> {
    let directory = File::open(stage.parent().context("missing clone parent")?)?;
    let name = b"pack\0";
    // The destination name is fixed inside a fresh private directory.
    let result = unsafe {
        libc::fclonefileat(
            source.as_raw_fd(),
            directory.as_raw_fd(),
            name.as_ptr().cast(),
            0,
        )
    };
    if result != 0 {
        return Err(io::Error::last_os_error()).context("APFS whole-file clone");
    }
    Ok(())
}

#[cfg(target_os = "linux")]
fn clone(source: &File, stage: &Path) -> Result<()> {
    const FICLONE: libc::c_ulong = 0x4004_9409;
    let destination = File::create_new(stage)?;
    // FICLONE takes the donor file descriptor by value.
    if unsafe { libc::ioctl(destination.as_raw_fd(), FICLONE, source.as_raw_fd()) } != 0 {
        return Err(io::Error::last_os_error()).context("whole-file FICLONE");
    }
    Ok(())
}

#[cfg(not(any(target_os = "macos", target_os = "linux")))]
fn clone(_: &File, _: &Path) -> Result<()> {
    bail!("this experiment supports macOS and Linux");
}

fn git_header(mut size: u64, output: &mut Vec<u8>) {
    output.extend_from_slice(b"PACK");
    output.extend_from_slice(&2u32.to_be_bytes());
    output.extend_from_slice(&1u32.to_be_bytes());
    let mut first = 0x30 | (size as u8 & 15);
    size >>= 4;
    while size != 0 {
        output.push(first | 128);
        first = size as u8 & 127;
        size >>= 7;
    }
    output.push(first);
    output.extend_from_slice(&[0x78, 0x01]);
}

fn compress_header(data: &[u8], finish: bool, output: &mut Vec<u8>) -> Result<()> {
    let mut compressor = Compress::new(Compression::best(), false);
    output.reserve(PAGE + 256);
    let flush = if finish {
        FlushCompress::Finish
    } else {
        FlushCompress::Full
    };
    let status = compressor.compress_vec(data, output, flush)?;
    ensure!(
        compressor.total_in() == data.len() as u64,
        "raw DEFLATE did not consume the complete source header"
    );
    if finish {
        ensure!(status == Status::StreamEnd, "raw DEFLATE did not finish");
    } else {
        ensure!(
            status == Status::Ok && output.ends_with(&[0, 0, 255, 255]),
            "raw DEFLATE did not leave a byte-aligned full-flush block"
        );
    }
    Ok(())
}

fn pad(output: &mut Vec<u8>, payload_len: u16, final_block: bool) -> Result<()> {
    let space = PAGE.checked_sub(output.len() + 5).ok_or(LayoutDeclined(
        "source header compression exceeds its 4 KiB reservation",
    ))?;
    let sixes = space % 5;
    if 6 * sixes > space {
        return Err(LayoutDeclined("source header leaves an unrepresentable DEFLATE gap").into());
    }
    for _ in 0..sixes {
        output.extend_from_slice(FIXED_STORED);
    }
    for _ in 0..(space - sixes * 6) / 5 {
        output.extend_from_slice(STORED);
    }
    output.push(u8::from(final_block));
    output.extend_from_slice(&payload_len.to_le_bytes());
    output.extend_from_slice(&(!payload_len).to_le_bytes());
    ensure!(output.len() == PAGE, "stored payload offset drifted");
    Ok(())
}

fn encode(source: &File, output: &File, size: u64, expected: &str) -> Result<Vec<(u64, usize)>> {
    // Positioned writes leave the buffered reader's sequential cursor unchanged.
    let mut reader = BufReader::with_capacity(STRIPE * 2, source);
    let mut input = vec![0; STRIPE];
    let mut prefix = Vec::with_capacity(PAGE + 256);
    let mut blob = Sha1::new();
    blob.update(format!("blob {size}\0").as_bytes());
    let mut pack = Sha1::new();
    let mut adler = Adler32::new();
    let mut spans = Vec::new();
    let mut offset = 0u64;
    let mut pack_end = 0u64;
    while offset < size {
        let count = (size - offset).min(STRIPE as u64) as usize;
        let bytes = &mut input[..count];
        reader.read_exact(bytes)?;
        blob.update(&*bytes);
        adler.write_slice(bytes);
        prefix.clear();
        if offset == 0 {
            git_header(size, &mut prefix);
        }
        let header_bytes = count.min(PAGE);
        let final_chunk = offset + count as u64 == size;
        if count <= PAGE {
            ensure!(final_chunk, "short intermediate stripe");
            compress_header(&bytes[..header_bytes], true, &mut prefix)?;
            if prefix.len() > PAGE {
                return Err(LayoutDeclined("final header exceeds its 4 KiB reservation").into());
            }
            output.write_all_at(&prefix, offset)?;
            pack.update(&prefix);
            pack_end = offset + prefix.len() as u64;
        } else {
            let payload = &bytes[PAGE..];
            compress_header(&bytes[..header_bytes], false, &mut prefix)?;
            pad(&mut prefix, u16::try_from(payload.len())?, final_chunk)?;
            output.write_all_at(&prefix, offset)?;
            pack.update(&prefix);
            pack.update(payload);
            let aligned = payload.len() / PAGE * PAGE;
            if aligned != 0 {
                spans.push((offset + PAGE as u64, aligned));
            }
            pack_end = offset + count as u64;
        }
        offset += count as u64;
    }
    ensure!(
        format!("{:x}", blob.finalize()) == expected,
        "source blob SHA-1 does not match requested OID"
    );
    let adler_bytes = adler.checksum().to_be_bytes();
    pack.update(adler_bytes);
    let digest = pack.finalize();
    output.write_all_at(&adler_bytes, pack_end)?;
    output.write_all_at(&digest, pack_end + 4)?;
    output.set_len(pack_end + 24)?;
    Ok(spans)
}

fn publish(source: &Path, expected: &str, destination: &Path) -> Result<()> {
    ensure!(
        expected.len() == 40
            && expected
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
        "expected a lowercase SHA-1 blob OID"
    );
    match destination.symlink_metadata() {
        Ok(_) => bail!("output already exists"),
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.into()),
    }
    let input = File::open(source)?;
    ensure!(input.metadata()?.is_file(), "source is not a regular file");
    let parent = destination
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let stage = tempfile::tempdir_in(parent)?;
    let path = stage.path().join("pack");
    clone(&input, &path)?;
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600))?;
    let pack = OpenOptions::new().read(true).write(true).open(&path)?;
    let size = pack.metadata()?.len();
    if size < (2 * PAGE) as u64 {
        return Err(LayoutDeclined("source has no complete untouched payload page").into());
    }

    // Read from the private clone, then rewrite only bytes already consumed.
    let spans = encode(&pack, &pack, size, expected)?;
    ensure!(
        !spans.is_empty(),
        "successful encoding has no shareable pages"
    );
    pack.sync_all()?;
    // Same-filesystem hard link keeps the clone's extents and atomically rejects any existing name.
    fs::hard_link(&path, destination).context("publish without replacing existing path")?;
    let mut output = io::stdout().lock();
    for (offset, length) in spans {
        writeln!(output, "{expected}\t{offset}\t{offset}\t{length}")?;
    }
    Ok(())
}

fn run() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if let [output, oid, source] = args.as_slice() {
        publish(
            &PathBuf::from(source),
            oid.to_str().context("OID is not UTF-8")?,
            &PathBuf::from(output),
        )
    } else {
        bail!("usage: mac-aligned-pack OUTPUT.pack SHA1-BLOB-OID SOURCE")
    }
}

fn main() {
    if let Err(error) = run() {
        let declined = error.downcast_ref::<LayoutDeclined>().is_some();
        eprintln!("{}: {error:#}", if declined { "declined" } else { "error" });
        std::process::exit(if declined { 2 } else { 1 });
    }
}
