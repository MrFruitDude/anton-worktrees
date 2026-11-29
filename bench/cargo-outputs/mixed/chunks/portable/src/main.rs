//! A bounded fixture study of independently readable compressed chunks.
use anyhow::{bail, ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashMap};
use std::fs::{File, OpenOptions};
use std::io::{BufReader, BufWriter, Read, Seek, SeekFrom, Write};
#[cfg(target_os = "linux")]
use std::os::fd::AsRawFd;
use std::os::unix::fs::{FileExt, OpenOptionsExt};
use std::path::{Component, Path, PathBuf};
use std::time::Instant;

const MAGIC: &[u8; 8] = b"ANTLAB03";
const MAX_FILE: usize = 256 << 20;
const MAX_UNIQUE_BYTES: usize = 512 << 20;
const MAX_INVENTORY: u64 = 16 << 20;
const MAX_INDEX: u64 = 32 << 20;
const MAX_FILES: usize = 4096;
const MAX_CHUNKS: usize = 262_144;
const MAX_RECIPE_REFS: usize = 1 << 20;
const MAX_DONOR_ANCHORS: usize = 2_500_000;

#[derive(Deserialize)]
struct InputFile {
    bytes: usize,
    sha256: String,
}
#[derive(Deserialize)]
struct Tree {
    root: PathBuf,
    files: BTreeMap<PathBuf, InputFile>,
}
#[derive(Deserialize)]
struct Inventory {
    groups: Vec<Tree>,
}

#[derive(Serialize, Deserialize)]
struct Chunk {
    offset: u64,
    stored: u32,
    raw: u32,
    #[serde(default, rename = "b", skip_serializing_if = "Option::is_none")]
    base: Option<u32>,
}
#[derive(Serialize, Deserialize)]
struct Item {
    path: String,
    recipe: u32,
    bytes: usize,
    sha256: String,
}
#[derive(Default, Serialize, Deserialize)]
struct Index {
    chunks: Vec<Chunk>,
    recipes: Vec<Vec<u32>>,
    items: Vec<Item>,
}

#[derive(Clone, Copy)]
enum Policy {
    Whole,
    Fixed,
    Gear,
}
impl Policy {
    fn parse(s: &str) -> Result<Self> {
        match s {
            "whole" => Ok(Self::Whole),
            "fixed" => Ok(Self::Fixed),
            "gear" => Ok(Self::Gear),
            _ => bail!("unknown chunk policy"),
        }
    }
}

// Deterministic SplitMix64 constants generate a byte-to-u64 gear table.
fn gear_table() -> [u64; 256] {
    let mut seed = 0_u64;
    std::array::from_fn(|_| {
        seed = seed.wrapping_add(0x9e3779b97f4a7c15);
        let mut z = (seed ^ (seed >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
        z ^ (z >> 31)
    })
}

fn boundary(bytes: &[u8], target: usize, policy: Policy, gear: &[u64; 256]) -> usize {
    match policy {
        Policy::Whole => return bytes.len(),
        Policy::Fixed => return bytes.len().min(target),
        Policy::Gear => {}
    }
    let min = target / 4;
    let max = (target * 4).min(bytes.len());
    let mut roll = 0_u64;
    for (pos, &byte) in bytes.iter().take(max).enumerate().skip(min) {
        roll = roll.wrapping_shl(1).wrapping_add(gear[byte as usize]);
        let mask = if pos < target {
            target * 2 - 1
        } else {
            target / 2 - 1
        };
        if roll & mask as u64 == 0 {
            return pos + 1;
        }
    }
    max
}

fn source(path: &Path) -> Result<File> {
    let mut options = OpenOptions::new();
    options
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    #[cfg(target_os = "linux")]
    options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOATIME);
    let file = options.open(path)?;
    ensure!(file.metadata()?.is_file(), "source is not a regular file");
    Ok(file)
}

fn same_bytes(mut input: &[u8], recipe: &[u32], chunks: &[Vec<u8>]) -> bool {
    for &id in recipe {
        let Some(rest) = input.strip_prefix(chunks[id as usize].as_slice()) else {
            return false;
        };
        input = rest;
    }
    input.is_empty()
}

fn inventory(path: &Path) -> Result<Inventory> {
    let file = source(path)?;
    ensure!(
        file.metadata()?.len() <= MAX_INVENTORY,
        "inventory exceeds size limit"
    );
    let inventory: Inventory =
        serde_json::from_reader(BufReader::new(file.take(MAX_INVENTORY + 1)))?;
    ensure!(
        inventory.groups.len() <= MAX_FILES,
        "too many inventory groups"
    );
    let mut count = 0;
    for tree in &inventory.groups {
        count += tree.files.len();
        ensure!(count <= MAX_FILES, "too many inventory files");
        for (path, file) in &tree.files {
            ensure!(
                !path.as_os_str().is_empty()
                    && path.as_os_str().len() <= 4096
                    && path
                        .components()
                        .all(|part| matches!(part, Component::Normal(_))),
                "invalid inventory path"
            );
            ensure!(file.bytes <= MAX_FILE, "source exceeds per-file size limit");
        }
    }
    ensure!(count > 0, "inventory has zero files");
    Ok(inventory)
}

fn key(bytes: &[u8]) -> [u8; 32] {
    Sha256::digest(bytes).into()
}

// Sample evenly across authenticated, distinct input files. Training sees a
// bounded number of bytewise-distinct spans without loading all inputs at once.
fn train(inventory: &Inventory, capacity: usize) -> Result<(Vec<u8>, usize, usize)> {
    const SAMPLE: usize = 1024;
    const PER_FILE: usize = 24;
    if capacity == 0 {
        return Ok((Vec::new(), 0, 0));
    }
    ensure!((4096..=128 << 10).contains(&capacity));
    let mut sources = BTreeMap::new();
    for tree in &inventory.groups {
        for (relative, record) in &tree.files {
            ensure!(relative
                .components()
                .all(|c| matches!(c, Component::Normal(_))));
            if record.bytes >= SAMPLE {
                sources
                    .entry(&record.sha256)
                    .or_insert((&tree.root, relative, record.bytes));
            }
        }
    }
    let mut samples = HashMap::new();
    let mut ordered = Vec::new();
    for (root, relative, size) in sources.into_values().take(512) {
        let file = source(&root.join(relative))?;
        for segment in 0..PER_FILE {
            let offset = (size - SAMPLE) * segment / (PER_FILE - 1);
            let mut data = vec![0; SAMPLE];
            file.read_exact_at(&mut data, offset as u64)?;
            let hits: &mut Vec<usize> = samples.entry(key(&data)).or_default();
            if !hits.iter().any(|&i| ordered[i] == data) {
                hits.push(ordered.len());
                ordered.push(data);
            }
        }
    }
    let count = ordered.len();
    let trained = zstd::dict::from_samples(&ordered, capacity)?;
    Ok((trained, count, count * SAMPLE))
}

#[cfg(target_os = "linux")]
fn discard_cache(file: &File, start: u64, len: u64) -> Result<()> {
    let page = unsafe { libc::sysconf(libc::_SC_PAGESIZE) };
    ensure!(page > 0);
    let page = page as u64;
    let aligned = start / page * page;
    let rounded = (start + len - aligned).div_ceil(page) * page;
    let status = unsafe {
        libc::posix_fadvise(
            file.as_raw_fd(),
            aligned as libc::off_t,
            rounded as libc::off_t,
            libc::POSIX_FADV_DONTNEED,
        )
    };
    if status != 0 {
        return Err(std::io::Error::from_raw_os_error(status).into());
    }
    Ok(())
}

// Select content-dependent exact anchors without reference to chunk offsets.
fn anchors(bytes: &[u8]) -> Vec<u64> {
    let mut anchors: Vec<_> = bytes
        .windows(8)
        .map(|w| u64::from_le_bytes(w.try_into().unwrap()))
        .filter_map(|value| {
            if value.rotate_left(8) == value {
                return None;
            }
            let mut mix = (value ^ (value >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
            mix = (mix ^ (mix >> 27)).wrapping_mul(0x94d049bb133111eb);
            mix ^= mix >> 31;
            (mix & 127 == 0).then_some((mix, value))
        })
        .collect();
    anchors.sort_unstable();
    anchors.dedup();
    anchors.truncate(48);
    anchors.into_iter().map(|(_, value)| value).collect()
}

fn donors(index: &HashMap<u64, Vec<u32>>, keys: &[u64]) -> Vec<u32> {
    let mut scores = HashMap::<u32, usize>::new();
    for key in keys {
        if let Some(ids) = index.get(key).filter(|ids| ids.len() < 9) {
            for &id in ids {
                *scores.entry(id).or_default() += 1;
            }
        }
    }
    let mut scores: Vec<_> = scores
        .into_iter()
        .filter(|(_, score)| *score >= 2)
        .collect();
    scores.sort_unstable_by_key(|&(id, score)| (std::cmp::Reverse(score), id));
    scores.into_iter().take(2).map(|(id, _)| id).collect()
}

fn pack(
    manifest: &Path,
    dest: &Path,
    policy: Policy,
    target: usize,
    level: i32,
    capacity: usize,
    delta: bool,
) -> Result<()> {
    ensure!(target.is_power_of_two() && (1024..=1024 * 1024).contains(&target));
    let start = Instant::now();
    let inventory = inventory(manifest)?;
    ensure!(!dest.try_exists()?, "destination exists");
    let parent = dest
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let staging = tempfile::NamedTempFile::new_in(parent)?;
    let mut writer = BufWriter::new(staging.as_file());
    let mut dict: HashMap<[u8; 32], Vec<u32>> = HashMap::new();
    let mut dedup_recipes = HashMap::new();
    let mut file_recipes: HashMap<String, Vec<u32>> = HashMap::new();
    let mut reused_file_recipes = 0;
    let mut unique_bytes = 0;
    let mut recipe_refs = 0;
    let mut originals: Vec<Vec<u8>> = vec![];
    let mut index = Index::default();
    let training = Instant::now();
    let (dictionary, sample_count, sample_bytes) = train(&inventory, capacity)?;
    let train_s = training.elapsed().as_secs_f64();
    writer.write_all(&dictionary)?;
    let mut codec = zstd::bulk::Compressor::with_dictionary(level, &dictionary)?;
    let mut delta_codec = zstd::bulk::Compressor::new(level)?;
    let mut donor_index = HashMap::<u64, Vec<u32>>::new();
    let mut delta_chunks = 0;
    let mut delta_probes = 0;
    let mut net_delta_bytes_saved = 0;
    let gear = gear_table();
    let mut offset = dictionary.len() as u64;
    let mut logical = 0;
    for (number, tree) in inventory.groups.iter().enumerate() {
        for (relative, file) in &tree.files {
            ensure!(relative
                .components()
                .all(|c| matches!(c, Component::Normal(_))));
            ensure!(file.bytes <= MAX_FILE);
            let mut plaintext = Vec::with_capacity(file.bytes);
            source(&tree.root.join(relative))?
                .take((MAX_FILE + 1) as u64)
                .read_to_end(&mut plaintext)?;
            ensure!(
                plaintext.len() == file.bytes
                    && format!("{:x}", Sha256::digest(&plaintext)) == file.sha256,
                "inventory entry changed"
            );
            logical += plaintext.len();
            let earlier = file_recipes.entry(file.sha256.clone()).or_default();
            let matched = earlier
                .iter()
                .copied()
                .find(|&id| same_bytes(&plaintext, &index.recipes[id as usize], &originals));
            let recipe_id = if let Some(id) = matched {
                reused_file_recipes += 1;
                id
            } else {
                let mut bytes = plaintext.as_slice();
                let mut recipe = Vec::new();
                while !bytes.is_empty() {
                    let end = boundary(bytes, target, policy, &gear);
                    let (this, rest) = bytes.split_at(end);
                    bytes = rest;
                    let candidates = dict.entry(key(this)).or_default();
                    let found = candidates
                        .iter()
                        .copied()
                        .find(|id| originals[*id as usize] == this);
                    let id = if let Some(id) = found {
                        id
                    } else {
                        ensure!(
                            index.chunks.len() < MAX_CHUNKS,
                            "unique chunk count exceeds limit"
                        );
                        unique_bytes += this.len();
                        ensure!(
                            unique_bytes <= MAX_UNIQUE_BYTES,
                            "unique plaintext exceeds memory limit"
                        );
                        let compressed = codec.compress(this)?;
                        let mut stored = if compressed.len() < this.len() {
                            compressed
                        } else {
                            this.to_vec()
                        };
                        let mut base = None;
                        let mut cost = stored.len();
                        let independent_bytes = cost;
                        let id = u32::try_from(index.chunks.len())?;
                        if delta {
                            let keys = anchors(this);
                            for donor in donors(&donor_index, &keys) {
                                let bytes = &originals[donor as usize];
                                delta_codec.set_dictionary(level, bytes)?;
                                let candidate = delta_codec.compress(this)?;
                                delta_probes += 1;
                                // ","b":" plus the decimal chunk index in the JSON index.
                                let serialized = candidate.len()
                                    + 6
                                    + donor.checked_ilog10().unwrap_or(0) as usize;
                                if serialized < cost {
                                    cost = serialized;
                                    stored = candidate;
                                    base = Some(donor);
                                }
                            }
                            if base.is_none() {
                                for key in keys {
                                    ensure!(
                                        donor_index.len() < MAX_DONOR_ANCHORS
                                            || donor_index.contains_key(&key),
                                        "donor anchor count exceeds limit"
                                    );
                                    let ids = donor_index.entry(key).or_default();
                                    // Nine entries mark common anchors; ignore them at lookup.
                                    if ids.len() < 9 {
                                        ids.push(id);
                                    }
                                }
                            } else {
                                delta_chunks += 1;
                                net_delta_bytes_saved += independent_bytes - cost;
                            }
                        }
                        writer.write_all(&stored)?;
                        candidates.push(id);
                        index.chunks.push(Chunk {
                            offset,
                            stored: stored.len() as u32,
                            raw: this.len() as u32,
                            base,
                        });
                        offset += stored.len() as u64;
                        originals.push(this.to_vec());
                        id
                    };
                    recipe.push(id);
                }
                let recipe_id = match dedup_recipes.entry(recipe.clone()) {
                    std::collections::hash_map::Entry::Occupied(entry) => *entry.get(),
                    std::collections::hash_map::Entry::Vacant(entry) => {
                        recipe_refs += recipe.len();
                        ensure!(
                            recipe_refs <= MAX_RECIPE_REFS,
                            "recipe references exceed limit"
                        );
                        let id = u32::try_from(index.recipes.len())?;
                        index.recipes.push(recipe);
                        *entry.insert(id)
                    }
                };
                earlier.push(recipe_id);
                recipe_id
            };
            index.items.push(Item {
                path: format!("tree-{number:02}/{}", relative.display()),
                recipe: recipe_id,
                bytes: file.bytes,
                sha256: file.sha256.clone(),
            });
        }
    }
    let encoded_index = serde_json::to_vec(&index)?;
    ensure!(
        encoded_index.len() as u64 <= MAX_INDEX,
        "index exceeds size limit"
    );
    writer.write_all(&encoded_index)?;
    writer.write_all(&offset.to_le_bytes())?;
    writer.write_all(&(dictionary.len() as u64).to_le_bytes())?;
    writer.write_all(MAGIC)?;
    writer.flush()?;
    writer.get_ref().sync_all()?;
    let archive_bytes = writer.get_ref().metadata()?.len();
    drop(writer);
    staging.persist_noclobber(dest)?;
    File::open(parent)?.sync_all()?;
    println!(
        "{}",
        json!({"files":index.items.len(),"unique_chunks":index.chunks.len(),"unique_recipes":index.recipes.len(),
        "logical":logical,"payload":offset-dictionary.len() as u64,"bytes":archive_bytes,
        "reused_file_recipes":reused_file_recipes,"unique_plaintext_bytes":unique_bytes,
        "level":level,"dictionary_bytes":dictionary.len(),"dictionary_sha256":format!("{:x}", Sha256::digest(&dictionary)),
        "delta":delta,"delta_chunks":delta_chunks,"delta_probes":delta_probes,"net_delta_bytes_saved":net_delta_bytes_saved,
        "sample_count":sample_count,"sample_bytes":sample_bytes,"train_s":train_s,"pack_s":start.elapsed().as_secs_f64()})
    );
    Ok(())
}

struct Archive {
    file: File,
    index: Index,
    starts: Vec<Vec<usize>>,
    codec: zstd::bulk::Decompressor<'static>,
    delta_codec: zstd::bulk::Decompressor<'static>,
}

impl Archive {
    fn open(path: &Path) -> Result<Self> {
        let mut file = source(path)?;
        let trailer = file.seek(SeekFrom::End(-24))?;
        let mut tail = [0; 24];
        file.read_exact(&mut tail)?;
        ensure!(&tail[16..] == MAGIC, "invalid trailer");
        let offset = u64::from_le_bytes(tail[..8].try_into()?);
        ensure!(
            offset <= trailer && trailer - offset <= MAX_INDEX,
            "invalid index length"
        );
        let dictionary_bytes = u64::from_le_bytes(tail[8..16].try_into()?);
        ensure!(dictionary_bytes <= offset && dictionary_bytes <= 128 << 10);
        file.seek(SeekFrom::Start(0))?;
        let mut dictionary = vec![0; dictionary_bytes as usize];
        file.read_exact(&mut dictionary)?;
        file.seek(SeekFrom::Start(offset))?;
        let index: Index =
            serde_json::from_reader(BufReader::new((&mut file).take(trailer - offset)))?;
        ensure!(
            index.chunks.len() <= MAX_CHUNKS
                && index.items.len() <= MAX_FILES
                && !index.items.is_empty()
                && index.recipes.len() <= MAX_FILES,
            "archive count exceeds limit or is empty"
        );
        for (id, chunk) in index.chunks.iter().enumerate() {
            if let Some(base) = chunk.base {
                let base = base as usize;
                ensure!(base < id && index.chunks[base].base.is_none() && chunk.stored < chunk.raw);
            }
            ensure!(
                chunk.raw != 0
                    && chunk.raw as usize <= MAX_FILE
                    && chunk.stored != 0
                    && chunk.stored <= chunk.raw
            );
            ensure!(chunk.offset >= dictionary_bytes);
            ensure!(chunk
                .offset
                .checked_add(chunk.stored as u64)
                .is_some_and(|end| end <= offset));
        }
        let mut starts = Vec::with_capacity(index.recipes.len());
        let mut recipe_refs = 0;
        for recipe in &index.recipes {
            recipe_refs += recipe.len();
            ensure!(
                recipe_refs <= MAX_RECIPE_REFS,
                "recipe references exceed limit"
            );
            let mut offsets = vec![0_usize];
            for &id in recipe {
                let chunk = index
                    .chunks
                    .get(id as usize)
                    .context("invalid chunk index")?;
                let end = offsets
                    .last()
                    .unwrap()
                    .checked_add(chunk.raw as usize)
                    .context("size overflow")?;
                ensure!(end <= MAX_FILE);
                offsets.push(end);
            }
            starts.push(offsets);
        }
        for item in &index.items {
            ensure!(starts.get(item.recipe as usize).and_then(|v| v.last()) == Some(&item.bytes));
        }
        Ok(Self {
            file,
            index,
            starts,
            codec: zstd::bulk::Decompressor::with_dictionary(&dictionary)?,
            delta_codec: zstd::bulk::Decompressor::new()?,
        })
    }

    #[cfg(target_os = "linux")]
    fn discard_item_range(&self, item_id: usize, offset: usize, len: usize) -> Result<()> {
        if len == 0 {
            return Ok(());
        }
        let item = &self.index.items[item_id];
        let recipe = &self.index.recipes[item.recipe as usize];
        let starts = &self.starts[item.recipe as usize];
        let first = starts.partition_point(|p| *p <= offset) - 1;
        let last = starts.partition_point(|p| *p < offset + len);
        for &id in &recipe[first..last] {
            let chunk = &self.index.chunks[id as usize];
            discard_cache(&self.file, chunk.offset, chunk.stored as u64)?;
            if let Some(base) = chunk.base {
                let donor = &self.index.chunks[base as usize];
                discard_cache(&self.file, donor.offset, donor.stored as u64)?;
            }
        }
        Ok(())
    }

    fn stored_bytes(&self, id: u32) -> Result<Vec<u8>> {
        let chunk = &self.index.chunks[id as usize];
        let mut bytes = vec![0; chunk.stored as usize];
        self.file.read_exact_at(&mut bytes, chunk.offset)?;
        Ok(bytes)
    }

    fn plain(&mut self, id: u32) -> Result<Vec<u8>> {
        let c = &self.index.chunks[id as usize];
        let stored = self.stored_bytes(id)?;
        let plain = if c.stored == c.raw {
            stored
        } else if let Some(base) = c.base {
            let donor = &self.index.chunks[base as usize];
            let bytes = self.stored_bytes(base)?;
            let dictionary = if donor.stored == donor.raw {
                bytes
            } else {
                self.codec.decompress(&bytes, donor.raw as usize)?
            };
            ensure!(dictionary.len() == donor.raw as usize);
            self.delta_codec.set_dictionary(&dictionary)?;
            self.delta_codec.decompress(&stored, c.raw as usize)?
        } else {
            self.codec.decompress(&stored, c.raw as usize)?
        };
        ensure!(plain.len() == c.raw as usize);
        Ok(plain)
    }

    fn read_at(&mut self, item_id: usize, offset: usize, len: usize) -> Result<Vec<u8>> {
        let item = &self.index.items[item_id];
        ensure!(
            offset <= item.bytes && len <= item.bytes - offset,
            "invalid read range"
        );
        let recipe = item.recipe as usize;
        let mut block = self.starts[recipe].partition_point(|p| *p <= offset) - 1;
        let mut out = Vec::with_capacity(len);
        while out.len() < len {
            let plain = self.plain(self.index.recipes[recipe][block])?;
            let from = (offset + out.len()) - self.starts[recipe][block];
            let count = (len - out.len()).min(plain.len() - from);
            out.extend_from_slice(&plain[from..from + count]);
            block += 1;
        }
        Ok(out)
    }
}

fn verify(path: &Path, manifest: &Path) -> Result<()> {
    #[cfg(target_os = "linux")]
    discard_cache(&source(path)?, 0, 0)?;
    let loaded = Instant::now();
    let mut archive = Archive::open(path)?;
    let open_ms = loaded.elapsed().as_secs_f64() * 1000.;
    let inventory = inventory(manifest)?;
    let mut expected = Vec::new();
    for (n, group) in inventory.groups.iter().enumerate() {
        for (rel, record) in &group.files {
            let item = archive
                .index
                .items
                .get(expected.len())
                .context("file missing from archive")?;
            ensure!(
                item.path == format!("tree-{n:02}/{}", rel.display())
                    && item.sha256 == record.sha256
                    && item.bytes == record.bytes,
                "wrong archive entry"
            );
            expected.push((group.root.join(rel), record));
        }
    }
    ensure!(
        expected.len() == archive.index.items.len() && !expected.is_empty(),
        "empty or inconsistent inventory"
    );
    let start = Instant::now();
    for (i, (_, record)) in expected.iter().enumerate() {
        let bytes = archive.read_at(i, 0, record.bytes)?;
        ensure!(
            format!("{:x}", Sha256::digest(bytes)) == record.sha256,
            "file content changed"
        );
    }
    let verified_s = start.elapsed().as_secs_f64();
    let mut packed = Vec::new();
    let mut normal = Vec::new();
    #[cfg(target_os = "linux")]
    let mut cold = Vec::new();
    let mut state = 0x2219_u64;
    let mut next = || {
        state = state
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        state
    };
    for turn in 0..1024 {
        let i = (next() as usize) % expected.len();
        let (path, rec) = &expected[i];
        ensure!(
            archive.index.items[i].sha256 == rec.sha256
                && archive.index.items[i].bytes == rec.bytes
        );
        let len = 4096.min(rec.bytes);
        let offset = (next() as usize) % (rec.bytes - len + 1);
        let file = source(path)?;

        let raw = || -> Result<_> {
            let t = Instant::now();

            let mut bytes = vec![0; len];
            file.read_exact_at(&mut bytes, offset as u64)?;
            Ok((t.elapsed().as_nanos(), bytes))
        };
        let mut read = || -> Result<_> {
            let t = Instant::now();
            let bytes = archive.read_at(i, offset, len)?;
            Ok((t.elapsed().as_nanos(), bytes))
        };
        {
            // Both measured reads start with precisely these file ranges cached.
            let (_, ordinary) = raw()?;
            let (_, archived) = read()?;
            ensure!(ordinary == archived);
        }
        let (a, b) = if turn % 2 == 0 {
            (raw()?, read()?)
        } else {
            let b = read()?;
            (raw()?, b)
        };
        ensure!(a.1 == b.1);
        normal.push(a.0);
        packed.push(b.0);
        #[cfg(target_os = "linux")]
        {
            archive.discard_item_range(i, offset, len)?;
            let t = Instant::now();
            let advised = archive.read_at(i, offset, len)?;
            cold.push(t.elapsed().as_nanos());
            ensure!(advised == a.1);
        }
    }
    let percentiles = |v: &mut Vec<u128>| {
        v.sort_unstable();
        json!({"p50_us":v[511] as f64/1000.,
        "p95_us":v[972] as f64/1000.})
    };
    #[cfg(target_os = "linux")]
    let advised = percentiles(&mut cold);
    #[cfg(not(target_os = "linux"))]
    let advised = serde_json::Value::Null;
    println!(
        "{}",
        json!({"files_verified":expected.len(),"verify_s":verified_s,"open_ms":open_ms,
        "reads_verified":1024,"native_read":percentiles(&mut normal),"packed_read":percentiles(&mut packed),
        "packed_advised_cold_read":advised})
    );
    Ok(())
}

fn read_range(path: &Path, name: &str, offset: usize, length: usize) -> Result<()> {
    let mut archive = Archive::open(path)?;
    let id = archive
        .index
        .items
        .iter()
        .position(|item| item.path == name)
        .context("unknown archive path")?;
    let data = archive.read_at(id, offset, length)?;
    std::io::stdout().lock().write_all(&data)?;
    Ok(())
}

fn main() -> Result<()> {
    let a: Vec<_> = std::env::args().collect();
    match a.get(1).map(String::as_str) {
        Some("pack") if a.len() == 9 => pack(
            a[2].as_ref(),
            a[3].as_ref(),
            Policy::parse(&a[4])?,
            a[5].parse()?,
            a[6].parse()?,
            a[7].parse()?,
            a[8].parse()?,
        ),
        Some("verify") if a.len() == 4 => verify(a[2].as_ref(), a[3].as_ref()),
        Some("read") if a.len() == 6 => read_range(a[2].as_ref(), &a[3], a[4].parse()?, a[5].parse()?),
        _ => bail!("pack INVENTORY NEW_FILE whole|fixed|gear TARGET ZSTD_LEVEL DICTIONARY_BYTES DELTA_BOOL or verify ARCHIVE INVENTORY or read ARCHIVE NAME OFFSET LENGTH"),
    }
}
