use anyhow::{bail, ensure, Context, Result};
use sha1::{Digest, Sha1};
use std::collections::HashSet;
use std::ffi::OsString;
use std::fs::File;
use std::io::{self, BufRead, BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use tempfile::NamedTempFile;

#[cfg(target_os = "linux")]
mod clone_layout;

const PAGE: usize = 4096;
// Stored DEFLATE blocks use a 16-bit length. Keep each new file span page aligned.
const BLOCK: usize = 15 * PAGE;
const EMPTY_STORED: &[u8] = &[0, 0, 0, 255, 255];
// A fixed-Huffman end-of-block followed by an empty stored block, six bytes in all.
const EMPTY_FIXED_STORED: &[u8] = &[2, 0, 0, 0, 255, 255];

struct Pack<W> {
    output: W,
    digest: Sha1,
    position: u64,
}

trait PackOutput: Write {
    fn source(&self, path: &Path) -> Result<File> {
        Ok(File::open(path)?)
    }

    fn put_span(&mut self, _source: &File, _offset: u64, bytes: &[u8]) -> Result<()> {
        Ok(self.write_all(bytes)?)
    }

    fn reads_staged_pack(&self) -> bool {
        false
    }

    fn clone_span(&mut self, _source: &File, _offset: u64, _length: usize) -> Result<()> {
        bail!("pack output does not support staging clone ranges");
    }

    fn staged_reader(&mut self, _offset: u64) -> Result<Box<dyn Read + '_>> {
        bail!("pack output does not support staged reads");
    }
}

impl PackOutput for BufWriter<&mut File> {}

impl<W: Write> Pack<W> {
    fn put(&mut self, bytes: &[u8]) -> Result<()> {
        self.output.write_all(bytes)?;
        self.digest.update(bytes);
        self.position += bytes.len() as u64;
        Ok(())
    }

    fn object_header(&mut self, kind: u8, mut size: u64) -> Result<()> {
        let mut byte = (kind << 4) | (size as u8 & 15);
        size >>= 4;
        while size != 0 {
            self.put(&[byte | 128])?;
            byte = size as u8 & 127;
            size >>= 7;
        }
        self.put(&[byte])
    }
}

impl<W: PackOutput> Pack<W> {
    fn put_span(&mut self, source: &File, offset: u64, bytes: &[u8]) -> Result<()> {
        self.output.put_span(source, offset, bytes)?;
        self.digest.update(bytes);
        self.position += bytes.len() as u64;
        Ok(())
    }
}

fn padding_len(position: u64) -> usize {
    let mut size = (PAGE - ((position % PAGE as u64) as usize + 5) % PAGE) % PAGE;
    // Any sufficiently large size is a sum of 5-byte and 6-byte empty blocks.
    while 6 * (size % 5) > size {
        size += PAGE;
    }
    size
}

fn padding(position: u64, out: &mut Vec<u8>) {
    out.clear();
    let size = padding_len(position);
    let sixes = size % 5;
    for _ in 0..sixes {
        out.extend_from_slice(EMPTY_FIXED_STORED);
    }
    for _ in 0..(size - 6 * sixes) / 5 {
        out.extend_from_slice(EMPTY_STORED);
    }
}

// RFC 1950 permits delaying the modulus for at most 5552 bytes with 32-bit sums.
fn update_adler(bytes: &[u8], a: &mut u32, b: &mut u32) {
    for group in bytes.chunks(5552) {
        for &byte in group {
            *a += u32::from(byte);
            *b += *a;
        }
        *a %= 65521;
        *b %= 65521;
    }
}

const EMPTY_OID: &str = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391";

fn delta_size(mut size: u64, bytes: &mut Vec<u8>) {
    while size >= 128 {
        bytes.push((size as u8) | 128);
        size >>= 7;
    }
    bytes.push(size as u8);
}

// A valid Git delta whose only operation is copying the original prefix of its base.
fn prefix_delta(size: u64, base_size: u64) -> Vec<u8> {
    let mut bytes = Vec::new();
    delta_size(base_size, &mut bytes);
    delta_size(size, &mut bytes);
    let mut offset = 0u64;
    while offset < size {
        let length = (size - offset).min(0xff_ffff);
        let opcode = bytes.len();
        bytes.push(0x80);
        for (i, value) in (offset as u32)
            .to_le_bytes()
            .into_iter()
            .chain((length as u32).to_le_bytes()[..3].iter().copied())
            .enumerate()
        {
            if value != 0 {
                bytes[opcode] |= 1 << i;
                bytes.push(value);
            }
        }
        offset += length;
    }
    bytes
}

fn block_header(len: usize, last: bool) -> Result<[u8; 5]> {
    let len = u16::try_from(len)?;
    let [lo, hi] = len.to_le_bytes();
    Ok([u8::from(last), lo, hi, !lo, !hi])
}

fn store_header<W: Write>(pack: &mut Pack<W>, len: usize, last: bool) -> Result<()> {
    pack.put(&block_header(len, last)?)
}

fn store_block<W: Write>(pack: &mut Pack<W>, bytes: &[u8], last: bool) -> Result<()> {
    store_header(pack, bytes.len(), last)?;
    pack.put(bytes)
}

fn blocks(size: u64) -> impl Iterator<Item = (u64, usize)> {
    (0..size.max(1))
        .step_by(BLOCK)
        .map(move |offset| (offset, (size - offset).min(BLOCK as u64) as usize))
}

struct BlobHashes {
    blob: Sha1,
    base: Option<Sha1>,
    a: u32,
    b: u32,
}

impl BlobHashes {
    fn update(&mut self, bytes: &[u8]) {
        self.blob.update(bytes);
        if let Some(hash) = &mut self.base {
            hash.update(bytes);
        }
        update_adler(bytes, &mut self.a, &mut self.b);
    }
}

fn stage_body<W: PackOutput, M: Write>(
    pack: &mut Pack<W>,
    spans: &mut M,
    file: &mut File,
    oid: &str,
    size: u64,
    private_base: bool,
) -> Result<u64> {
    let start = pack.position;
    let mut pad = Vec::with_capacity(PAGE + 20);
    let mut edge = [0; PAGE];
    for (offset, length) in blocks(size) {
        if length >= PAGE {
            padding(pack.position, &mut pad);
            pack.output.write_all(&pad)?;
            pack.position += pad.len() as u64;
            writeln!(
                spans,
                "{oid}\t{}\t{offset}\t{}",
                pack.position + 5,
                length / PAGE * PAGE
            )?;
        }
        let header = block_header(length, offset + length as u64 == size && !private_base)?;
        pack.output.write_all(&header)?;
        pack.position += header.len() as u64;
        let aligned = length / PAGE * PAGE;
        if aligned != 0 {
            pack.output.clone_span(file, offset, aligned)?;
        }
        let tail = &mut edge[..length - aligned];
        if !tail.is_empty() {
            file.seek(SeekFrom::Start(offset + aligned as u64))?;
            file.read_exact(tail)?;
            pack.output.write_all(tail)?;
        }
        pack.position += length as u64;
    }
    ensure!(
        file.metadata()?.len() == size,
        "file size changed while staging"
    );
    Ok(start)
}

fn hash_staged_body<W: PackOutput>(
    pack: &mut Pack<W>,
    mut position: u64,
    size: u64,
    hashes: &mut BlobHashes,
) -> Result<()> {
    let capacity = (pack.position - position).min(1 << 20) as usize;
    let mut input = BufReader::with_capacity(capacity, pack.output.staged_reader(position)?);
    let mut buffer = vec![0; BLOCK.min(capacity)];
    for (_, length) in blocks(size) {
        let framing = if length >= PAGE {
            padding_len(position) + 5
        } else {
            5
        };
        input.read_exact(&mut buffer[..framing])?;
        pack.digest.update(&buffer[..framing]);
        input.read_exact(&mut buffer[..length])?;
        pack.digest.update(&buffer[..length]);
        hashes.update(&buffer[..length]);
        position += (framing + length) as u64;
    }
    ensure!(position == pack.position, "staged pack length mismatch");
    Ok(())
}

fn write_blob<W: PackOutput, M: Write>(
    pack: &mut Pack<W>,
    spans: &mut M,
    oid: &str,
    path: &Path,
    private_base: bool,
) -> Result<Option<String>> {
    let mut file = pack.output.source(path)?;
    let metadata = file.metadata()?;
    ensure!(metadata.is_file(), "expected a regular input file");
    let size = metadata.len();
    let suffix: Vec<_> = if private_base {
        ensure!(
            size > 0 && size <= u64::from(u32::MAX),
            "delta-base mode supports nonempty blobs up to 4 GiB minus one byte"
        );
        [b"\0Anton aligned Git base\0".as_slice(), oid.as_bytes()].concat()
    } else {
        Vec::new()
    };
    let stored_size = size + suffix.len() as u64;
    let base = private_base.then(|| {
        let mut hash = Sha1::new();
        hash.update(format!("blob {stored_size}\0").as_bytes());
        hash
    });
    pack.object_header(3, stored_size)?;
    pack.put(&[0x78, 0x01])?;
    let mut blob = Sha1::new();
    blob.update(format!("blob {size}\0").as_bytes());
    let mut hashes = BlobHashes {
        blob,
        base,
        a: 1,
        b: 0,
    };
    if pack.output.reads_staged_pack() {
        let start = stage_body(pack, spans, &mut file, oid, size, private_base)?;
        hash_staged_body(pack, start, size, &mut hashes)?;
    } else {
        let mut buffer = vec![0; BLOCK];
        let mut pad = Vec::with_capacity(PAGE + 20);
        for (offset, length) in blocks(size) {
            let final_block = offset + length as u64 == size;
            let bytes = &mut buffer[..length];
            file.read_exact(bytes)?;
            if length >= PAGE {
                padding(pack.position, &mut pad);
                pack.put(&pad)?;
                writeln!(
                    spans,
                    "{oid}\t{}\t{offset}\t{}",
                    pack.position + 5,
                    length / PAGE * PAGE
                )?;
            }
            store_header(pack, length, final_block && !private_base)?;
            let aligned = length / PAGE * PAGE;
            if aligned != 0 {
                pack.put_span(&file, offset, &bytes[..aligned])?;
            }
            pack.put(&bytes[aligned..])?;
            hashes.update(bytes);
        }
        ensure!(file.read(&mut [0])? == 0, "file grew while reading");
    }
    let BlobHashes {
        blob,
        base,
        mut a,
        mut b,
    } = hashes;
    ensure!(format!("{:x}", blob.finalize()) == oid, "blob OID mismatch");
    if private_base {
        store_block(pack, &suffix, true)?;
        update_adler(&suffix, &mut a, &mut b);
    }
    pack.put(&((b << 16) | a).to_be_bytes())?;
    let Some(mut base) = base else {
        return Ok(None);
    };
    base.update(&suffix);
    let base_id = base.finalize();
    let delta = prefix_delta(size, stored_size);
    pack.object_header(7, delta.len() as u64)?;
    pack.put(&base_id)?;
    pack.put(&[0x78, 0x01])?;
    store_block(pack, &delta, true)?;
    let (mut a, mut b) = (1, 0);
    update_adler(&delta, &mut a, &mut b);
    pack.put(&((b << 16) | a).to_be_bytes())?;
    Ok(Some(format!("{:x}", base_id)))
}

fn manifest(path: &Path) -> Result<Vec<(String, PathBuf)>> {
    let file = BufReader::new(File::open(path)?);
    let mut seen = HashSet::new();
    let mut inputs = Vec::new();
    for (n, line) in file.lines().enumerate() {
        let line = line?;
        let (oid, path) = line
            .split_once('\t')
            .with_context(|| format!("missing tab on line {}", n + 1))?;
        ensure!(
            oid.len() == 40
                && oid
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
            "invalid SHA-1 on line {}",
            n + 1
        );
        ensure!(seen.insert(oid.to_owned()), "duplicate blob {oid}");
        let path = PathBuf::from(path);
        ensure!(
            path.is_absolute(),
            "expected absolute path on line {}",
            n + 1
        );
        inputs.push((oid.to_owned(), path));
    }
    Ok(inputs)
}

fn write_pack<W: PackOutput>(
    output: W,
    spanfile: &mut File,
    inputs: Vec<(String, PathBuf)>,
    delta_base: bool,
) -> Result<sha1::digest::Output<Sha1>> {
    let mut ids: HashSet<_> = inputs.iter().map(|(oid, _)| oid.clone()).collect();
    let helpers = inputs
        .iter()
        .filter(|(oid, _)| delta_base && oid != EMPTY_OID)
        .count();
    let count = u32::try_from(
        inputs
            .len()
            .checked_add(helpers)
            .context("object count overflow")?,
    )?;
    let mut spans = BufWriter::new(spanfile);
    let mut pack = Pack {
        output,
        digest: Sha1::new(),
        position: 0,
    };
    pack.put(b"PACK")?;
    pack.put(&2u32.to_be_bytes())?;
    pack.put(&count.to_be_bytes())?;
    for (oid, path) in inputs {
        let helper = write_blob(
            &mut pack,
            &mut spans,
            &oid,
            &path,
            delta_base && oid != EMPTY_OID,
        )
        .with_context(|| format!("{} ({oid})", path.display()))?;
        if let Some(id) = helper {
            ensure!(ids.insert(id), "duplicate base object");
        }
    }
    let pack_id = pack.digest.finalize();
    pack.output.write_all(&pack_id)?;
    pack.output.flush()?;
    spans.flush()?;
    Ok(pack_id)
}

fn run(
    output: &Path,
    manifest_path: &Path,
    delta_base: bool,
    bind_map: bool,
    clone_layout: bool,
    pack_readback: bool,
) -> Result<()> {
    let inputs = manifest(manifest_path)?;
    let dir = output
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut temporary = NamedTempFile::new_in(dir)?;
    // Spool spans separately so a changed input can never advertise an incomplete pack.
    let mut spanfile = tempfile::tempfile_in(dir)?;
    let pack_id = if clone_layout || pack_readback {
        #[cfg(target_os = "linux")]
        {
            let writer =
                clone_layout::CloneLayout::new(temporary.as_file_mut(), dir, pack_readback)?;
            write_pack(writer, &mut spanfile, inputs, delta_base)?
        }
        #[cfg(not(target_os = "linux"))]
        bail!("--clone-layout and --pack-readback require Linux Btrfs");
    } else {
        let writer = BufWriter::new(temporary.as_file_mut());
        write_pack(writer, &mut spanfile, inputs, delta_base)?
    };
    temporary.as_file().sync_all()?;
    temporary.persist_noclobber(output)?;
    spanfile.rewind()?;
    let mut stdout = io::stdout().lock();
    if bind_map {
        writeln!(stdout, "anton-pack-spans-v1\t{pack_id:x}")?;
    }
    io::copy(&mut spanfile, &mut stdout)?;
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<OsString> = std::env::args_os().skip(1).collect();
    let (bind_map, args) = match args.as_slice() {
        [flag, rest @ ..] if flag == "--bind-map" => (true, rest),
        rest => (false, rest),
    };
    let (clone_layout, args) = match args {
        [flag, rest @ ..] if flag == "--clone-layout" => (true, rest),
        rest => (false, rest),
    };
    let (pack_readback, args) = match args {
        [flag, rest @ ..] if flag == "--pack-readback" => (true, rest),
        rest => (false, rest),
    };
    match args {
        [output, manifest] => run(
            Path::new(output), Path::new(manifest), false, bind_map, clone_layout, pack_readback,
        ),
        [flag, output, manifest] if flag == "--delta-base" => {
            run(Path::new(output), Path::new(manifest), true, bind_map, clone_layout, pack_readback)
        }
        _ => bail!(
            "usage: aligned-pack [--bind-map] [--clone-layout] [--pack-readback] [--delta-base] OUTPUT.pack MANIFEST.tsv"
        ),
    }
}
