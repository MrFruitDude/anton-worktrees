//! Lossless archives for repeated build artifacts.
mod check_cache;
mod commands;
mod publish;
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs::{File, OpenOptions};
use std::io::{BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::os::unix::fs::{FileExt, OpenOptionsExt};
use std::path::{Component, Path, PathBuf};
use std::time::Instant;

const MAGIC: &[u8; 8] = b"ANTLAB05";
const LEGACY: &[u8; 8] = b"ANTLAB03";
const MAX_FILE: usize = 256 << 20;
const MAX_TWO_HOP_BLOCK: usize = 1 << 20;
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
    sha256: Option<String>,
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

fn boundary(bytes: &[u8], gear: &[u64; 256]) -> usize {
    let target = 4096;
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
    #[cfg(target_os = "linux")]
    let flags = libc::O_NOFOLLOW | libc::O_NONBLOCK;
    let file = match options.open(path) {
        #[cfg(target_os = "linux")]
        Err(err) if err.raw_os_error() == Some(libc::EPERM) => {
            options.custom_flags(flags).open(path)?
        }
        result => result?,
    };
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
            ensure!(
                file.sha256
                    .as_ref()
                    .is_some_and(|digest| digest.len() == 64
                        && digest.bytes().all(|c| c.is_ascii_hexdigit())),
                "inventory requires SHA-256 for each file"
            );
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
        let file = commands::input_at(root, relative)?;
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

fn pack_files(inventory: Inventory, dest: &Path, capacity: usize) -> Result<()> {
    const LEVEL: i32 = 12;
    let start = Instant::now();
    let staging = publish::PendingFile::new(dest)?;
    let mut writer = BufWriter::new(staging.file());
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
    let mut codec = zstd::bulk::Compressor::with_dictionary(LEVEL, &dictionary)?;
    let mut delta_codec = zstd::bulk::Compressor::new(LEVEL)?;
    let mut donor_index = HashMap::<u64, Vec<u32>>::new();
    let mut intermediate_index = HashMap::<u64, Vec<u32>>::new();
    let mut second_hop_chunks = 0;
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
            let plaintext = commands::read_input(&tree.root, relative, file.bytes)?;
            let sha256 = format!("{:x}", Sha256::digest(&plaintext));
            ensure!(
                plaintext.len() == file.bytes
                    && file
                        .sha256
                        .as_ref()
                        .is_none_or(|expected| *expected == sha256),
                "inventory entry changed"
            );
            logical += plaintext.len();
            let earlier = file_recipes.entry(sha256.clone()).or_default();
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
                    let end = boundary(bytes, &gear);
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
                        {
                            let keys = anchors(this);
                            let direct = donors(&donor_index, &keys);
                            let indirect = donors(&intermediate_index, &keys);
                            for donor in direct.into_iter().chain(indirect) {
                                let candidate_chunk = &index.chunks[donor as usize];
                                if let Some(parent) = candidate_chunk.base {
                                    if this.len() > MAX_TWO_HOP_BLOCK
                                        || candidate_chunk.raw as usize > MAX_TWO_HOP_BLOCK
                                        || index.chunks[parent as usize].raw as usize
                                            > MAX_TWO_HOP_BLOCK
                                    {
                                        continue;
                                    }
                                }
                                let bytes = &originals[donor as usize];
                                delta_codec.set_dictionary(LEVEL, bytes)?;
                                let candidate = delta_codec.compress(this)?;
                                delta_probes += 1;
                                // ","b":" plus the decimal chunk index in the JSON index.
                                let serialized = candidate.len()
                                    + 6
                                    + donor.checked_ilog10().unwrap_or(0) as usize;
                                let is_indirect = index.chunks[donor as usize].base.is_some();
                                let indirect_cost = if is_indirect { 48 } else { 0 };
                                if serialized + indirect_cost < cost {
                                    cost = serialized + indirect_cost;
                                    stored = candidate;
                                    base = Some(donor);
                                }
                            }
                            let depth = base.map_or(0, |donor| {
                                1 + usize::from(index.chunks[donor as usize].base.is_some())
                            });
                            second_hop_chunks += usize::from(depth == 2);
                            if depth < 2 {
                                let anchors_total = donor_index.len() + intermediate_index.len();
                                let table = if depth == 0 {
                                    &mut donor_index
                                } else {
                                    &mut intermediate_index
                                };
                                let mut new_anchors = 0;
                                for key in keys {
                                    let new = !table.contains_key(&key);
                                    if new && anchors_total + new_anchors >= MAX_DONOR_ANCHORS {
                                        continue;
                                    }
                                    new_anchors += usize::from(new);
                                    let ids = table.entry(key).or_default();
                                    // Nine entries mark common anchors; ignore them at lookup.
                                    if ids.len() < 9 {
                                        ids.push(id);
                                    }
                                }
                            }
                            if depth > 0 {
                                delta_chunks += 1;
                                let donor = base.unwrap();
                                let encoded_cost =
                                    stored.len() + 6 + donor.checked_ilog10().unwrap_or(0) as usize;
                                net_delta_bytes_saved += independent_bytes - encoded_cost;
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
                sha256,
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
    let magic = if second_hop_chunks == 0 {
        LEGACY
    } else {
        MAGIC
    };
    writer.write_all(magic)?;
    writer.flush()?;
    let archive_bytes = writer.get_ref().metadata()?.len();
    drop(writer);
    staging.publish()?;
    println!(
        "{}",
        json!({"files":index.items.len(),"unique_chunks":index.chunks.len(),"unique_recipes":index.recipes.len(),
        "logical":logical,"payload":offset-dictionary.len() as u64,"bytes":archive_bytes,
        "reused_file_recipes":reused_file_recipes,"unique_plaintext_bytes":unique_bytes,
        "level":LEVEL,"dictionary_bytes":dictionary.len(),"dictionary_sha256":format!("{:x}", Sha256::digest(&dictionary)),
        "delta":true,"delta_chunks":delta_chunks,"second_hop_chunks":second_hop_chunks,"delta_probes":delta_probes,"net_delta_bytes_saved":net_delta_bytes_saved,
        "sample_count":sample_count,"sample_bytes":sample_bytes,"train_s":train_s,"pack_s":start.elapsed().as_secs_f64()})
    );
    Ok(())
}

struct Archive {
    file: File,
    index: Index,
    codec: zstd::bulk::Decompressor<'static>,
    delta_codec: zstd::bulk::Decompressor<'static>,
}

impl Archive {
    fn open(path: &Path) -> Result<Self> {
        let mut file = source(path)?;
        let trailer = file.seek(SeekFrom::End(-24))?;
        let mut tail = [0; 24];
        file.read_exact(&mut tail)?;
        ensure!(
            &tail[16..] == MAGIC || &tail[16..] == LEGACY,
            "invalid trailer"
        );
        let max_depth = if &tail[16..] == LEGACY { 1 } else { 2 };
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
        let mut depths = vec![0_u8; index.chunks.len()];
        for (id, chunk) in index.chunks.iter().enumerate() {
            if let Some(base) = chunk.base {
                let base = base as usize;
                ensure!(base < id && chunk.stored < chunk.raw);
                depths[id] = depths[base] + 1;
                ensure!(depths[id] <= max_depth, "donor chain exceeds format limit");
                if depths[id] == 2 {
                    let parent = index.chunks[base].base.context("missing donor parent")? as usize;
                    ensure!(
                        [id, base, parent]
                            .iter()
                            .all(|&part| { index.chunks[part].raw as usize <= MAX_TWO_HOP_BLOCK }),
                        "two-hop block exceeds decoder bound"
                    );
                }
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
        let mut sizes = Vec::with_capacity(index.recipes.len());
        let mut recipe_refs = 0;
        for recipe in &index.recipes {
            recipe_refs += recipe.len();
            ensure!(
                recipe_refs <= MAX_RECIPE_REFS,
                "recipe references exceed limit"
            );
            let mut size = 0_usize;
            for &id in recipe {
                let chunk = index
                    .chunks
                    .get(id as usize)
                    .context("invalid chunk index")?;
                size = size
                    .checked_add(chunk.raw as usize)
                    .context("size overflow")?;
                ensure!(size <= MAX_FILE);
            }
            sizes.push(size);
        }
        let mut names = HashSet::with_capacity(index.items.len());
        for item in &index.items {
            ensure!(
                sizes.get(item.recipe as usize) == Some(&item.bytes),
                "incorrect recipe size"
            );
            ensure!(
                item.path.len() <= 4110
                    && item.path.contains('/')
                    && item
                        .path
                        .split('/')
                        .all(|part| !matches!(part, "" | "." | "..") && !part.contains('\0'))
                    && names.insert(item.path.as_str()),
                "invalid or duplicate archived path"
            );
            ensure!(
                item.sha256.len() == 64
                    && item
                        .sha256
                        .bytes()
                        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
                "invalid SHA-256 digest"
            );
        }
        for item in &index.items {
            ensure!(
                !Path::new(&item.path)
                    .ancestors()
                    .skip(1)
                    .any(|p| names.contains(p.to_str().unwrap())),
                "file is also a directory"
            );
        }
        Ok(Self {
            file,
            index,
            codec: zstd::bulk::Decompressor::with_dictionary(&dictionary)?,
            delta_codec: zstd::bulk::Decompressor::new()?,
        })
    }

    fn stored_bytes(&self, id: u32) -> Result<Vec<u8>> {
        let chunk = &self.index.chunks[id as usize];
        let mut bytes = vec![0; chunk.stored as usize];
        self.file.read_exact_at(&mut bytes, chunk.offset)?;
        Ok(bytes)
    }

    fn plain(&mut self, id: u32) -> Result<Vec<u8>> {
        self.decode_block(id, Self::plain)
    }

    fn decode_block<B: AsRef<[u8]>>(
        &mut self,
        id: u32,
        read_donor: impl FnOnce(&mut Self, u32) -> Result<B>,
    ) -> Result<Vec<u8>> {
        let c = &self.index.chunks[id as usize];
        let (raw, stored_len, base) = (c.raw as usize, c.stored as usize, c.base);
        let stored = self.stored_bytes(id)?;
        let plain = if stored_len == raw {
            stored
        } else if let Some(base) = base {
            let dictionary = read_donor(self, base)?;
            self.delta_codec.set_dictionary(dictionary.as_ref())?;
            self.delta_codec.decompress(&stored, raw)?
        } else {
            self.codec.decompress(&stored, raw)?
        };
        ensure!(plain.len() == raw);
        Ok(plain)
    }
}

fn main() -> Result<()> {
    let args = std::env::args_os().skip(1).collect::<Vec<_>>();
    commands::run(&args)
}
