use anyhow::{bail, ensure, Context, Result};
use sha1::{Digest, Sha1};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File},
    io::{self, Write},
    path::{Path, PathBuf},
    process::Command,
    time::Instant,
};
use tempfile::NamedTempFile;

const HEADER: usize = 12;
const SHA1: usize = 20;
const PAGE: usize = 4096;

#[derive(Clone, Debug, PartialEq, Eq)]
struct Shape {
    kind: String,
    depth: usize,
    base: Option<String>,
}

#[derive(Debug)]
struct Entry {
    oid: String,
    offset: usize,
    size: usize,
    shape: Shape,
}

struct Verified {
    ordered: Vec<Entry>,
    graph: BTreeMap<String, Shape>,
}

fn command(binary: &Path) -> Command {
    let mut command = Command::new(binary);
    command
        .env_clear()
        .env("PATH", std::env::var_os("PATH").unwrap_or_default());
    command
        .env("LC_ALL", "C")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .env("GIT_CONFIG_GLOBAL", "/dev/null");
    command
}

fn git(repo: &Path) -> Command {
    let mut git = command(Path::new("git"));
    git.arg("-C").arg(repo);
    git
}

fn checked(command: &mut Command) -> Result<Vec<u8>> {
    let result = command.output().with_context(|| format!("{command:?}"))?;
    ensure!(
        result.status.success(),
        "{command:?} failed: {}",
        String::from_utf8_lossy(&result.stderr)
    );
    Ok(result.stdout)
}

fn canonical_oid(value: &str) -> bool {
    value.len() == 40
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn oid_bytes(oid: &str) -> Result<[u8; SHA1]> {
    ensure!(canonical_oid(oid), "invalid SHA-1 object ID");
    let mut result = [0; SHA1];
    for (i, byte) in result.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&oid[i * 2..i * 2 + 2], 16)?;
    }
    Ok(result)
}

fn pack_header(bytes: &[u8]) -> Result<(usize, usize, String)> {
    ensure!(
        bytes.len() >= HEADER + SHA1 && &bytes[..4] == b"PACK",
        "invalid pack header"
    );
    let version = u32::from_be_bytes(bytes[4..8].try_into()?);
    ensure!(
        matches!(version, 2 | 3),
        "unsupported pack version {version}"
    );
    let count = u32::from_be_bytes(bytes[8..12].try_into()?) as usize;
    let end = bytes.len() - SHA1;
    let checksum = Sha1::digest(&bytes[..end]);
    ensure!(checksum[..] == bytes[end..], "input pack checksum mismatch");
    Ok((count, end, format!("{checksum:x}")))
}

fn verify(repo: &Path, index: &Path, count: usize, pack_end: usize) -> Result<Verified> {
    let result = String::from_utf8(checked(git(repo).arg("verify-pack").arg("-v").arg(index))?)?;
    let mut ordered = Vec::new();
    let mut graph = BTreeMap::new();
    for line in result.lines() {
        let fields = line.split_whitespace().collect::<Vec<_>>();
        let Some(&oid) = fields.first().filter(|oid| canonical_oid(oid)) else {
            continue;
        };
        ensure!(
            matches!(fields.len(), 5 | 7),
            "unexpected verify-pack object row"
        );
        let kind = fields[1];
        ensure!(
            matches!(kind, "blob" | "tree" | "commit" | "tag"),
            "unsupported Git object type"
        );
        let packed_size: usize = fields[3].parse()?;
        let offset: usize = fields[4].parse()?;
        ensure!(
            offset >= HEADER && offset < pack_end && packed_size > 0,
            "invalid object bounds"
        );
        let (depth, base) = if fields.len() == 7 {
            let depth: usize = fields[5].parse()?;
            ensure!(depth > 0 && canonical_oid(fields[6]), "invalid delta graph");
            (depth, Some(fields[6].to_owned()))
        } else {
            (0, None)
        };
        let shape = Shape {
            kind: kind.to_owned(),
            depth,
            base,
        };
        ensure!(
            graph.insert(oid.to_owned(), shape.clone()).is_none(),
            "duplicate object ID"
        );
        ordered.push(Entry {
            oid: oid.to_owned(),
            offset,
            size: packed_size,
            shape,
        });
    }
    ensure!(
        ordered.len() == count,
        "verified object count differs from the pack header"
    );
    ordered.sort_unstable_by_key(|entry| entry.offset);
    let mut next = HEADER;
    for entry in &ordered {
        ensure!(entry.offset == next, "object layout has a gap or overlap");
        next = next
            .checked_add(entry.size)
            .context("pack offset overflow")?;
        if let Some(base) = &entry.shape.base {
            let donor = graph
                .get(base)
                .context("delta base missing from the pack")?;
            ensure!(
                donor.kind == entry.shape.kind
                    && donor.depth.checked_add(1) == Some(entry.shape.depth),
                "invalid delta depth or type"
            );
        }
    }
    ensure!(
        next == pack_end,
        "object layout does not end at the pack trailer"
    );
    Ok(Verified { ordered, graph })
}

fn new_bare(repo: &Path) -> Result<()> {
    checked(
        command(Path::new("git"))
            .arg("init")
            .arg("-q")
            .arg("--bare")
            .arg("--object-format=sha1")
            .arg(repo),
    )?;
    Ok(())
}

fn index_pack(repo: &Path, source: File, hash: &str) -> Result<PathBuf> {
    let reply = String::from_utf8(checked(
        git(repo)
            .args(["index-pack", "--stdin", "--strict"])
            .stdin(source),
    )?)?;
    ensure!(
        reply.split_whitespace().last() == Some(hash),
        "Git indexed an unexpected pack"
    );
    Ok(repo.join("objects/pack").join(format!("pack-{hash}.idx")))
}

fn byte(record: &[u8], cursor: &mut usize) -> Result<u8> {
    let value = *record
        .get(*cursor)
        .context("truncated pack object header")?;
    *cursor += 1;
    Ok(value)
}

fn record_header(record: &[u8]) -> Result<(u8, usize)> {
    let mut cursor = 0;
    let first = byte(record, &mut cursor)?;
    let mut value = first;
    while value & 0x80 != 0 {
        ensure!(cursor < 10, "pack object size header overflows");
        value = byte(record, &mut cursor)?;
    }
    Ok(((first >> 4) & 7, cursor))
}

fn ofs_distance(record: &[u8], cursor: &mut usize) -> Result<usize> {
    let mut value = byte(record, cursor)?;
    let mut distance = usize::from(value & 0x7f);
    while value & 0x80 != 0 {
        value = byte(record, cursor)?;
        distance = distance
            .checked_add(1)
            .and_then(|d| d.checked_mul(128))
            .and_then(|d| d.checked_add(usize::from(value & 0x7f)))
            .context("offset delta distance overflow")?;
    }
    ensure!(distance != 0, "offset delta references itself");
    Ok(distance)
}

fn write_record(
    output: &mut impl Write,
    record: &[u8],
    entry: &Entry,
    positions: &BTreeMap<usize, &str>,
) -> Result<bool> {
    let (kind, size_header_end) = record_header(record)?;
    let mut cursor = size_header_end;
    if kind == 6 {
        let distance = ofs_distance(record, &mut cursor)?;
        let offset = entry
            .offset
            .checked_sub(distance)
            .context("offset delta before pack header")?;
        let base = entry
            .shape
            .base
            .as_deref()
            .context("offset delta has no verified base")?;
        ensure!(
            positions.get(&offset) == Some(&base),
            "offset delta base differs from verify-pack"
        );
        ensure!(cursor < record.len(), "offset delta payload missing");
        output.write_all(&[(record[0] & !0x70) | 0x70])?;
        output.write_all(&record[1..size_header_end])?;
        output.write_all(&oid_bytes(base)?)?;
        output.write_all(&record[cursor..])?;
        return Ok(true);
    }
    if kind == 7 {
        let base = entry
            .shape
            .base
            .as_deref()
            .context("reference delta has no verified base")?;
        let end = cursor + SHA1;
        ensure!(
            end < record.len() && record[cursor..end] == oid_bytes(base)?,
            "reference delta base differs from verify-pack"
        );
    } else {
        let expected = match entry.shape.kind.as_str() {
            "commit" => 1,
            "tree" => 2,
            "blob" => 3,
            "tag" => 4,
            _ => unreachable!("verified native object type"),
        };
        ensure!(
            kind == expected && entry.shape.base.is_none(),
            "pack object type differs from verify-pack"
        );
    }
    output.write_all(record)?;
    Ok(false)
}

struct HashingWriter<'a> {
    file: &'a mut File,
    digest: Sha1,
}

impl Write for HashingWriter<'_> {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        let size = self.file.write(bytes)?;
        self.digest.update(&bytes[..size]);
        Ok(size)
    }

    fn flush(&mut self) -> io::Result<()> {
        self.file.flush()
    }
}

fn span_receipts(
    raw: &[u8],
    aligned: &[u8],
    aligned_end: usize,
    blobs: &BTreeMap<String, PathBuf>,
) -> Result<()> {
    let payloads = blobs
        .iter()
        .map(|(oid, path)| Ok((oid.as_str(), fs::read(path)?)))
        .collect::<Result<BTreeMap<_, _>>>()?;
    let mut next: BTreeMap<&str, usize> = BTreeMap::new();
    for line in std::str::from_utf8(raw)?.lines() {
        let pieces = line.split('\t').collect::<Vec<_>>();
        ensure!(pieces.len() == 4, "unexpected aligned span receipt");
        let oid = pieces[0];
        let data = payloads
            .get(oid)
            .context("span refers to an unselected object")?;
        let position: usize = pieces[1].parse()?;
        let offset: usize = pieces[2].parse()?;
        let length: usize = pieces[3].parse()?;
        let target_end = offset.checked_add(length).context("span overflows asset")?;
        let source_end = position
            .checked_add(length)
            .context("span overflows pack")?;
        let expected = next.entry(oid).or_default();
        ensure!(
            offset == *expected
                && length > 0
                && position >= HEADER
                && source_end <= aligned_end
                && [position, offset, length]
                    .into_iter()
                    .all(|n| n % PAGE == 0)
                && data.get(offset..target_end) == aligned.get(position..source_end),
            "invalid aligned span for {oid}"
        );
        *expected = target_end;
    }
    for (oid, data) in payloads {
        ensure!(
            next.get(oid).copied().unwrap_or(0) == data.len() / PAGE * PAGE,
            "aligned receipts do not cover every complete page of {oid}"
        );
    }
    Ok(())
}

fn transform(input: &Path, selection: &Path, writer: &Path, destination: &Path) -> Result<()> {
    let start = Instant::now();
    ensure!(
        input
            .extension()
            .is_some_and(|extension| extension == "idx"),
        "input must be a .idx file"
    );
    ensure!(
        destination
            .extension()
            .is_some_and(|extension| extension == "pack"),
        "output must be a .pack file"
    );
    ensure!(!destination.try_exists()?, "output already exists");
    let selected = fs::read_to_string(selection)?;
    let mut choose = BTreeSet::new();
    for line in selected.lines() {
        let oid = line.trim();
        ensure!(
            canonical_oid(oid) && choose.insert(oid),
            "invalid or duplicate selected OID"
        );
    }
    ensure!(!choose.is_empty(), "no non-delta blobs selected");
    let work = tempfile::tempdir()?;
    let input_repo = work.path().join("input.git");
    new_bare(&input_repo)?;
    let input_pack = input.with_extension("pack");
    let bytes = fs::read(&input_pack).with_context(|| format!("read {}", input_pack.display()))?;
    let (count, end, pack_id) = pack_header(&bytes)?;
    let input_verified = {
        let pack = input_repo
            .join("objects/pack")
            .join(format!("pack-{pack_id}.pack"));
        fs::write(&pack, &bytes)?;
        let index = pack.with_extension("idx");
        fs::copy(input, &index)?;
        verify(&input_repo, &index, count, end)?
    };
    let input_check_ms = start.elapsed().as_millis();
    for oid in &choose {
        let shape = input_verified
            .graph
            .get(*oid)
            .context("selected object absent from pack")?;
        ensure!(
            shape.kind == "blob" && shape.depth == 0,
            "selected object must be a non-delta blob: {oid}"
        );
    }
    let input_manifest = work.path().join("blobs.tsv");
    let mut manifest = File::create(&input_manifest)?;
    let mut blobs = BTreeMap::new();
    for oid in &choose {
        let blob = work.path().join(oid);
        fs::write(
            &blob,
            checked(git(&input_repo).args(["cat-file", "blob", oid]))?,
        )?;
        let path = blob
            .to_str()
            .context("aligned writer needs UTF-8 input paths")?;
        ensure!(
            !path.contains(['\t', '\r', '\n']),
            "temporary path cannot be represented in TSV"
        );
        writeln!(manifest, "{oid}\t{path}")?;
        blobs.insert((*oid).to_owned(), blob);
    }
    drop(manifest);
    let aligned_path = work.path().join("selected.pack");
    let receipts = checked(command(writer).arg(&aligned_path).arg(&input_manifest))?;
    let aligned = fs::read(aligned_path)?;
    let (aligned_count, aligned_end, _) = pack_header(&aligned)?;
    ensure!(
        aligned_count == choose.len(),
        "aligned writer returned an unexpected object count"
    );
    span_receipts(&receipts, &aligned, aligned_end, &blobs)?;

    let parent = destination
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut temp = NamedTempFile::new_in(parent)?;
    let mut writing = HashingWriter {
        file: temp.as_file_mut(),
        digest: Sha1::new(),
    };
    writing.write_all(&bytes[..HEADER])?;
    writing.write_all(&aligned[HEADER..aligned_end])?;
    let positions = input_verified
        .ordered
        .iter()
        .map(|e| (e.offset, e.oid.as_str()))
        .collect();
    let mut converted = 0;
    for entry in &input_verified.ordered {
        if !choose.contains(entry.oid.as_str()) {
            let record = &bytes[entry.offset..entry.offset + entry.size];
            converted += usize::from(write_record(&mut writing, record, entry, &positions)?);
        }
    }
    let checksum = writing.digest.finalize();
    temp.write_all(&checksum)?;
    temp.as_file().sync_all()?;
    let assemble_ms = start.elapsed().as_millis() - input_check_ms;

    let output_repo = work.path().join("output.git");
    new_bare(&output_repo)?;
    let mut index_input = temp.reopen()?;
    use std::io::{Seek, SeekFrom};
    index_input.seek(SeekFrom::Start(0))?;
    let index = index_pack(&output_repo, index_input, &format!("{checksum:x}"))?;
    let output_end = usize::try_from(temp.as_file().metadata()?.len())? - SHA1;
    let output_graph = verify(&output_repo, &index, count, output_end)?;
    ensure!(
        input_verified.graph == output_graph.graph,
        "native verification found graph drift"
    );
    checked(git(&output_repo).args(["fsck", "--full", "--no-reflogs", "--no-dangling"]))?;
    temp.persist_noclobber(destination)
        .with_context(|| format!("publish {}", destination.display()))?;

    io::stdout().write_all(&receipts)?;
    eprintln!(
        "objects={count} aligned_bases={} ofs_converted={converted} input_check_ms={input_check_ms} assemble_ms={assemble_ms} output_check_ms={}",
        choose.len(), start.elapsed().as_millis() - input_check_ms - assemble_ms
    );
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if let [input, selection, writer, destination] = args.as_slice() {
        transform(
            Path::new(input),
            Path::new(selection),
            &fs::canonicalize(writer)?,
            Path::new(destination),
        )
    } else {
        bail!("usage: aligned-pack-transform INPUT.idx SELECTED-OIDS.txt ALIGNED-PACK-WRITER OUTPUT.pack")
    }
}
