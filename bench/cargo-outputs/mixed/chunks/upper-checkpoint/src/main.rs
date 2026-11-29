use anyhow::{bail, ensure, Context, Result};
use serde::Deserialize;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Cursor, Read, Write};
use std::os::unix::fs::{FileExt, OpenOptionsExt};
use std::path::{Component, Path, PathBuf};
use std::time::Instant;

mod archive;
use archive::Archive;
const MAGIC: &[u8; 8] = b"ANTUPP01";
const SIDE_MAX: usize = 32 << 20;

#[derive(Deserialize)]
struct Expected {
    path: String,
    before: String,
    after: String,
    bytes: usize,
}
struct Span {
    offset: usize,
    bytes: Vec<u8>,
}
struct Entry {
    item: usize,
    after: [u8; 32],
    spans: Vec<Span>,
}

fn hash(data: &[u8]) -> [u8; 32] {
    Sha256::digest(data).into()
}
fn hex(digest: [u8; 32]) -> String {
    digest.iter().map(|b| format!("{b:02x}")).collect()
}
fn digest_file(path: &Path) -> Result<[u8; 32]> {
    let mut file = source(path)?;
    let mut hasher = Sha256::new();
    io::copy(&mut file, &mut hasher)?;
    Ok(hasher.finalize().into())
}
pub fn source(path: &Path) -> Result<File> {
    Ok(OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NOATIME)
        .open(path)?)
}
fn upper_path(root: &Path, path: &str) -> Result<PathBuf> {
    ensure!(
        Path::new(path)
            .components()
            .all(|c| matches!(c, Component::Normal(_))),
        "unsafe path"
    );
    let (tree, tail) = path
        .split_once("/target/")
        .context("expected archive target path")?;
    let ordinal = tree
        .strip_prefix("tree-")
        .context("expected worktree ordinal")?;
    ensure!(ordinal.len() == 2 && ordinal.bytes().all(|b| b.is_ascii_digit()));
    let relative = Path::new(tail);
    ensure!(relative
        .components()
        .all(|c| matches!(c, Component::Normal(_))));
    Ok(root.join(format!("upper-{ordinal}")).join(relative))
}
fn exact_upper_paths(root: &Path, expected: &[Expected]) -> Result<()> {
    let mut pending = Vec::new();
    for entry in fs::read_dir(root)? {
        let entry = entry?;
        if entry.file_name().to_string_lossy().starts_with("upper-") {
            ensure!(
                entry.file_type()?.is_dir(),
                "upper root must be a directory"
            );
            pending.push(entry.path());
        }
    }
    let mut names = Vec::new();
    while let Some(path) = pending.pop() {
        let meta = path.symlink_metadata()?;
        if meta.is_dir() {
            for item in fs::read_dir(path)? {
                pending.push(item?.path());
            }
        } else {
            ensure!(meta.is_file(), "unsupported upper object");
            names.push(path);
        }
    }
    names.sort();
    let mut expected_names = expected
        .iter()
        .map(|r| upper_path(root, &r.path))
        .collect::<Result<Vec<_>>>()?;
    expected_names.sort();
    ensure!(
        names == expected_names,
        "unexpected upper files or missing changes"
    );
    Ok(())
}
fn spans(before: &[u8], after: &[u8]) -> Vec<Span> {
    let mut runs = Vec::new();
    let mut i = 0;
    while i < before.len() {
        if before[i] == after[i] {
            i += 1;
            continue;
        }
        let start = i;
        i += 1;
        while i < before.len() && before[i] != after[i] {
            i += 1;
        }
        runs.push(Span {
            offset: start,
            bytes: after[start..i].to_vec(),
        });
    }
    runs
}
fn number32(out: &mut Vec<u8>, value: usize) -> Result<()> {
    out.extend_from_slice(&u32::try_from(value)?.to_le_bytes());
    Ok(())
}
fn put(out: &Path, bytes: &[u8]) -> Result<()> {
    let folder = out
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut temp = tempfile::NamedTempFile::new_in(folder)?;
    temp.write_all(bytes)?;
    temp.as_file().sync_all()?;
    temp.persist_noclobber(out)?;
    File::open(folder)?.sync_all()?;
    Ok(())
}
fn number64(out: &mut Vec<u8>, value: usize) {
    out.extend_from_slice(&(value as u64).to_le_bytes());
}
fn fixed<const N: usize>(cursor: &mut Cursor<&[u8]>) -> Result<[u8; N]> {
    let mut bytes = [0; N];
    cursor.read_exact(&mut bytes)?;
    Ok(bytes)
}
fn get32(cursor: &mut Cursor<&[u8]>) -> Result<usize> {
    Ok(u32::from_le_bytes(fixed(cursor)?) as usize)
}
fn get64(cursor: &mut Cursor<&[u8]>) -> Result<usize> {
    Ok(usize::try_from(u64::from_le_bytes(fixed(cursor)?))?)
}
fn input(expected: &Path) -> Result<Vec<Expected>> {
    Ok(serde_json::from_reader(source(expected)?)?)
}
fn pack(base: &Path, upper: &Path, expected: &Path, output: &Path) -> Result<()> {
    let start = Instant::now();
    let archive_digest = digest_file(base)?;
    let mut archive = Archive::open(base)?;
    let expected = input(expected)?;
    exact_upper_paths(upper, &expected)?;
    let names: BTreeMap<_, _> = archive
        .index
        .items
        .iter()
        .enumerate()
        .map(|(id, item)| (item.path.clone(), id))
        .collect();
    let mut items = BTreeMap::new();
    for change in &expected {
        let id = *names
            .get(&change.path)
            .context("expected artifact absent from base")?;
        ensure!(
            items.insert(id, change).is_none(),
            "duplicate requested artifact"
        );
    }
    let mut out = MAGIC.to_vec();
    out.extend_from_slice(&archive_digest);
    number32(&mut out, items.len())?;
    let mut changed_bytes = 0;
    let mut span_count = 0;
    let mut compared = 0;
    for (id, change) in items {
        let item = &archive.index.items[id];
        ensure!(
            item.bytes == change.bytes && item.sha256 == change.before,
            "expected base metadata mismatch"
        );
        let orig = archive.read_at(id, 0, change.bytes)?;
        ensure!(hex(hash(&orig)) == change.before, "base checksum failure");
        let file = source(&upper_path(upper, &change.path)?)?;
        let meta = file.metadata()?;
        ensure!(
            meta.is_file() && meta.len() == change.bytes as u64,
            "only equal-size file edits supported"
        );
        let mut mutated = Vec::with_capacity(change.bytes);
        file.take(change.bytes as u64 + 1)
            .read_to_end(&mut mutated)?;
        let after = hash(&mutated);
        ensure!(
            mutated.len() == change.bytes && hex(after) == change.after,
            "unexpected edited content"
        );
        let changes = spans(&orig, &mutated);
        ensure!(!changes.is_empty(), "expected actual mutation");
        number32(&mut out, id)?;
        number64(&mut out, change.bytes);
        out.extend_from_slice(&after);
        number32(&mut out, changes.len())?;
        for change in changes {
            number64(&mut out, change.offset);
            number32(&mut out, change.bytes.len())?;
            out.extend_from_slice(&change.bytes);
            changed_bytes += change.bytes.len();
            span_count += 1;
            ensure!(out.len() < SIDE_MAX - 32, "checkpoint exceeds size cap");
        }
        compared += mutated.len();
    }
    out.extend_from_slice(&hash(&out));
    put(output, &out)?;
    println!(
        "{}",
        json!({"files":expected.len(),"compared_logical_bytes":compared,"stored_changed_bytes":changed_bytes,
         "spans":span_count,"sidecar_logical_bytes":out.len(),"base_sha256":hex(archive_digest),"pack_s":start.elapsed().as_secs_f64()})
    );
    Ok(())
}
fn load(sidecar: &Path, expected_base: [u8; 32], archive: &Archive) -> Result<Vec<Entry>> {
    let mut bytes = Vec::new();
    source(sidecar)?
        .take(SIDE_MAX as u64 + 1)
        .read_to_end(&mut bytes)?;
    ensure!((76..=SIDE_MAX).contains(&bytes.len()), "sidecar size");
    let (data, checksum) = bytes.split_at(bytes.len() - 32);
    ensure!(hash(data) == checksum, "sidecar checksum");
    let mut c = Cursor::new(data);
    ensure!(&fixed::<8>(&mut c)? == MAGIC, "sidecar version");
    ensure!(fixed::<32>(&mut c)? == expected_base, "wrong base digest");
    let count = get32(&mut c)?;
    ensure!(count <= archive.index.items.len(), "invalid entry count");
    let mut entries: Vec<Entry> = Vec::new();
    for _ in 0..count {
        let item = get32(&mut c)?;
        ensure!(
            entries.last().is_none_or(|old| old.item < item),
            "entries not distinct and sorted"
        );
        let info = archive.index.items.get(item).context("unknown item id")?;
        ensure!(get64(&mut c)? == info.bytes, "wrong item size");
        let after = fixed(&mut c)?;
        let num = get32(&mut c)?;
        ensure!(
            num > 0 && num <= (data.len() - c.position() as usize) / 13,
            "invalid span count"
        );
        let mut spans = Vec::new();
        let mut end = 0;
        for _ in 0..num {
            let offset = get64(&mut c)?;
            let len = get32(&mut c)?;
            ensure!(
                offset >= end && offset <= info.bytes && len > 0 && len <= info.bytes - offset,
                "invalid span bounds"
            );
            ensure!(len <= data.len() - c.position() as usize, "truncated span");
            let mut bytes = vec![0; len];
            c.read_exact(&mut bytes)?;
            spans.push(Span { offset, bytes });
            end = offset + len;
        }
        entries.push(Entry { item, after, spans });
    }
    ensure!(c.position() as usize == data.len(), "trailing sidecar data");
    Ok(entries)
}
fn projected(
    archive: &mut Archive,
    id: usize,
    offset: usize,
    len: usize,
    entry: Option<&Entry>,
) -> Result<Vec<u8>> {
    let mut bytes = archive.read_at(id, offset, len)?;
    if let Some(change) = entry {
        for run in &change.spans {
            let start = run.offset.max(offset);
            let end = (run.offset + run.bytes.len()).min(offset + len);
            if start < end {
                bytes[start - offset..end - offset]
                    .copy_from_slice(&run.bytes[start - run.offset..end - run.offset]);
            }
        }
    }
    Ok(bytes)
}
pub struct ReadView {
    archive: Archive,
    entries: Vec<Entry>,
}

impl ReadView {
    pub fn open(base: &Path, sidecar: &Path) -> Result<Self> {
        let digest = digest_file(base)?;
        let archive = Archive::open(base)?;
        let entries = load(sidecar, digest, &archive)?;
        Ok(Self { archive, entries })
    }

    pub fn entries(&self) -> impl Iterator<Item = (&str, usize)> {
        self.archive
            .index
            .items
            .iter()
            .map(|item| (item.path.as_str(), item.bytes))
    }

    pub fn read(&mut self, id: usize, offset: usize, len: usize) -> Result<Vec<u8>> {
        let entry = self
            .entries
            .binary_search_by_key(&id, |item| item.item)
            .ok()
            .map(|index| &self.entries[index]);
        projected(&mut self.archive, id, offset, len, entry)
    }
}

fn verified(
    base: &Path,
    side: &Path,
    upper: &Path,
    expected: &Path,
    restored: &Path,
) -> Result<()> {
    let start = Instant::now();
    let sha = digest_file(base)?;
    let mut archive = Archive::open(base)?;
    let changes = load(side, sha, &archive)?;
    let expected = input(expected)?;
    exact_upper_paths(upper, &expected)?;
    let by_path: BTreeMap<_, _> = expected.iter().map(|e| (e.path.as_str(), e)).collect();
    ensure!(by_path.len() == changes.len() && by_path.len() == expected.len());
    let map: BTreeMap<_, _> = changes.iter().map(|v| (v.item, v)).collect();
    fs::create_dir(restored)?;
    let mut all_files = 0;
    let mut restored_bytes = 0;
    let mut boundary_reads = 0;
    for id in 0..archive.index.items.len() {
        let item = &archive.index.items[id];
        let changed = map.get(&id).copied();
        let path = item.path.clone();
        let bytes = item.bytes;
        let expected_unchanged = item.sha256.clone();
        let output = projected(&mut archive, id, 0, bytes, changed)?;
        if let Some(change) = changed {
            let e = by_path
                .get(path.as_str())
                .context("unexpected changed item")?;
            ensure!(e.before == expected_unchanged && e.bytes == bytes);
            let f = source(&upper_path(upper, &path)?)?;
            ensure!(
                hash(&output) == change.after && hex(change.after) == e.after,
                "edited checksum mismatch"
            );
            ensure!(
                f.metadata()?.len() == bytes as u64
                    && digest_file(&upper_path(upper, &path)?)? == change.after,
                "upper checksum mismatch"
            );
            let target = restored.join(&path);
            fs::create_dir_all(target.parent().unwrap())?;
            put(&target, &output)?;
            restored_bytes += bytes;
            for run in &change.spans {
                let offset = run.offset.saturating_sub(17);
                let len = (bytes - offset).min(4096);
                let actual = projected(&mut archive, id, offset, len, changed)?;
                let mut ordinary = vec![0; len];
                f.read_exact_at(&mut ordinary, offset as u64)?;
                ensure!(actual == ordinary, "changed-range proof failed");
                boundary_reads += 1;
            }
        } else {
            ensure!(
                hex(hash(&output)) == expected_unchanged,
                "clean content checksum mismatch"
            );
        }
        all_files += 1;
    }
    let mut state = 0x7819_u64;
    let mut random = || {
        state = state
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        state as usize
    };
    for _ in 0..1024 {
        let entry = &changes[random() % changes.len()];
        let item = &archive.index.items[entry.item];
        let bytes = item.bytes;
        let path = item.path.clone();
        let len = bytes.min(4096);
        let offset = random() % (bytes - len + 1);
        let actual = projected(&mut archive, entry.item, offset, len, Some(entry))?;
        let mut ordinary = vec![0; len];
        source(&upper_path(upper, &path)?)?.read_exact_at(&mut ordinary, offset as u64)?;
        ensure!(actual == ordinary, "random-range parity failed");
    }
    for change in &expected {
        ensure!(
            hex(digest_file(&restored.join(&change.path))?) == change.after,
            "materialized checksum failure"
        );
    }
    println!(
        "{}",
        json!({"files_verified":all_files,"edited_files_restored":expected.len(),
        "restored_logical_bytes":restored_bytes,"changed_boundary_reads":boundary_reads,
        "random_range_reads":1024,"verify_restore_s":start.elapsed().as_secs_f64()})
    );
    Ok(())
}
fn restore(base: &Path, sidecar: &Path, destination: &Path) -> Result<()> {
    let start = Instant::now();
    let sha = digest_file(base)?;
    let mut archive = Archive::open(base)?;
    let entries = load(sidecar, sha, &archive)?;
    fs::create_dir(destination)?;
    let mut logical = 0;
    for change in &entries {
        let item = &archive.index.items[change.item];
        let path = PathBuf::from(&item.path);
        ensure!(
            path.components().all(|c| matches!(c, Component::Normal(_))),
            "unsafe archive path"
        );
        let len = item.bytes;
        let data = projected(&mut archive, change.item, 0, len, Some(change))?;
        ensure!(
            hash(&data) == change.after,
            "reconstructed artifact checksum"
        );
        let target = destination.join(path);
        fs::create_dir_all(target.parent().unwrap())?;
        put(&target, &data)?;
        logical += len;
    }
    println!(
        "{}",
        json!({"files":entries.len(),"logical":logical,"restore_s":start.elapsed().as_secs_f64()})
    );
    Ok(())
}
fn verify_base(base: &Path) -> Result<()> {
    let start = Instant::now();
    let digest = digest_file(base)?;
    let mut archive = Archive::open(base)?;
    let mut logical = 0;
    for id in 0..archive.index.items.len() {
        let item = &archive.index.items[id];
        let size = item.bytes;
        let expected = item.sha256.clone();
        let data = archive.read_at(id, 0, size)?;
        ensure!(
            hex(hash(&data)) == expected,
            "base content checksum mismatch"
        );
        logical += size;
    }
    println!(
        "{}",
        json!({"archive_sha256":hex(digest),"files_verified":archive.index.items.len(),
        "logical_bytes":logical,"verify_s":start.elapsed().as_secs_f64()})
    );
    Ok(())
}
fn main() -> Result<()> {
    let a: Vec<_> = std::env::args().collect();
    match a.get(1).map(String::as_str) {
        Some("pack") if a.len()==6 => pack(a[2].as_ref(),a[3].as_ref(),a[4].as_ref(),a[5].as_ref()),
        Some("verify-restore") if a.len()==7 => verified(a[2].as_ref(),a[3].as_ref(),a[4].as_ref(),a[5].as_ref(),a[6].as_ref()),
        Some("restore") if a.len()==5 => restore(a[2].as_ref(),a[3].as_ref(),a[4].as_ref()),
        Some("verify-base") if a.len()==3 => verify_base(a[2].as_ref()),
        _ => bail!("pack BASE LAYERS EXPECTED NEW_SIDECAR or verify-restore BASE SIDECAR LAYERS EXPECTED NEW_STAGING"),
    }
}
