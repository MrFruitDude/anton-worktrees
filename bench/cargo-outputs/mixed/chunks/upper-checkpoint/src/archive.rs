use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::File,
    io::{BufReader, Read, Seek, SeekFrom},
    os::unix::fs::FileExt,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
};
const MAGIC: &[u8; 8] = b"ANTLAB05";
const LEGACY: &[u8; 8] = b"ANTLAB03";
pub const MAX_FILE: usize = 256 << 20;
const MAX_TWO_HOP_BLOCK: usize = 1 << 20;
const MAX_INDEX: u64 = 32 << 20;
const MAX_FILES: usize = 4096;
const MAX_CHUNKS: usize = 262_144;
const MAX_RECIPE_REFS: usize = 1 << 20;
#[derive(Serialize, Deserialize)]
struct Chunk {
    offset: u64,
    stored: u32,
    raw: u32,
    #[serde(default, rename = "b", skip_serializing_if = "Option::is_none")]
    base: Option<u32>,
}
#[derive(Serialize, Deserialize)]
pub struct Item {
    pub path: String,
    recipe: u32,
    pub bytes: usize,
    pub sha256: String,
}
#[derive(Default, Serialize, Deserialize)]
pub struct Index {
    chunks: Vec<Chunk>,
    recipes: Vec<Vec<u32>>,
    pub items: Vec<Item>,
}

const CACHE_BUDGET: usize = 8 << 20;
const MAX_CACHE_ENTRIES: usize = 1024;
const ENTRY_CHARGE: usize = 128;

#[derive(Default)]
pub struct DecodeStats {
    pub hits: AtomicU64,
    pub cross_item_hits: AtomicU64,
    pub block_loads: AtomicU64,
    pub zstd_decodes: AtomicU64,
    pub archive_stored_bytes: AtomicU64,
    pub evictions: AtomicU64,
    pub cache_charge: AtomicU64,
    pub cache_high_water: AtomicU64,
    pub cache_entries: AtomicU64,
}

enum Block {
    Owned(Vec<u8>),
    Shared(Arc<Vec<u8>>),
}

impl AsRef<[u8]> for Block {
    fn as_ref(&self) -> &[u8] {
        match self {
            Self::Owned(bytes) => bytes,
            Self::Shared(bytes) => bytes,
        }
    }
}

struct CachedBlock {
    bytes: Arc<Vec<u8>>,
    last_item: usize,
    last_access: u64,
}

#[derive(Default)]
struct DecodeCache {
    entries: BTreeMap<u32, CachedBlock>,
    recency: BTreeSet<(u64, u32)>,
    sequence: u64,
    charge: usize,
}

impl DecodeCache {
    fn get(&mut self, id: u32, item: usize, stats: Option<&DecodeStats>) -> Option<Block> {
        let entry = self.entries.get_mut(&id)?;
        if let Some(stats) = stats {
            stats.hits.fetch_add(1, Ordering::Relaxed);
            if entry.last_item != item {
                stats.cross_item_hits.fetch_add(1, Ordering::Relaxed);
            }
        }
        self.recency.remove(&(entry.last_access, id));
        self.sequence += 1;
        entry.last_access = self.sequence;
        entry.last_item = item;
        self.recency.insert((entry.last_access, id));
        Some(Block::Shared(Arc::clone(&entry.bytes)))
    }

    fn insert(
        &mut self,
        id: u32,
        item: usize,
        bytes: Vec<u8>,
        stats: Option<&DecodeStats>,
    ) -> Block {
        let charge = bytes.capacity() + ENTRY_CHARGE;
        if charge > CACHE_BUDGET {
            return Block::Owned(bytes);
        }
        while self.charge + charge > CACHE_BUDGET || self.entries.len() == MAX_CACHE_ENTRIES {
            let (_, oldest) = self.recency.pop_first().unwrap();
            let evicted = self.entries.remove(&oldest).unwrap();
            self.charge -= evicted.bytes.capacity() + ENTRY_CHARGE;
            if let Some(stats) = stats {
                stats.evictions.fetch_add(1, Ordering::Relaxed);
            }
        }
        let bytes = Arc::new(bytes);
        self.sequence += 1;
        self.entries.insert(
            id,
            CachedBlock {
                bytes: Arc::clone(&bytes),
                last_item: item,
                last_access: self.sequence,
            },
        );
        self.recency.insert((self.sequence, id));
        self.charge += charge;
        if let Some(stats) = stats {
            stats
                .cache_charge
                .store(self.charge as u64, Ordering::Relaxed);
            stats
                .cache_high_water
                .fetch_max(self.charge as u64, Ordering::Relaxed);
            stats
                .cache_entries
                .store(self.entries.len() as u64, Ordering::Relaxed);
        }
        Block::Shared(bytes)
    }
}

pub struct Archive {
    file: File,
    pub index: Index,
    starts: Vec<Vec<usize>>,
    codec: zstd::bulk::Decompressor<'static>,
    delta_codec: zstd::bulk::Decompressor<'static>,
    decoded: Option<DecodeCache>,
    stats: Option<Arc<DecodeStats>>,
}

impl Archive {
    pub fn open(mut file: File) -> Result<Self> {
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
            decoded: None,
            stats: None,
        })
    }

    fn stored_bytes(&self, id: u32) -> Result<Vec<u8>> {
        let chunk = &self.index.chunks[id as usize];
        let mut bytes = vec![0; chunk.stored as usize];
        self.file.read_exact_at(&mut bytes, chunk.offset)?;
        Ok(bytes)
    }

    pub fn configure_cache(&mut self, enabled: bool, collect: bool) -> Option<Arc<DecodeStats>> {
        self.decoded = enabled.then(DecodeCache::default);
        self.stats = collect.then(|| Arc::new(DecodeStats::default()));
        self.stats.clone()
    }

    fn plain(&mut self, id: u32, item: usize) -> Result<Block> {
        if let Some(cache) = &mut self.decoded {
            if let Some(block) = cache.get(id, item, self.stats.as_deref()) {
                return Ok(block);
            }
        }
        let c = &self.index.chunks[id as usize];
        let (raw, stored_len, base) = (c.raw as usize, c.stored as usize, c.base);
        let stored = self.stored_bytes(id)?;
        if let Some(stats) = &self.stats {
            stats.block_loads.fetch_add(1, Ordering::Relaxed);
            stats
                .archive_stored_bytes
                .fetch_add(stored.len() as u64, Ordering::Relaxed);
        }
        let plain = if stored_len == raw {
            stored
        } else if let Some(base) = base {
            let dictionary = self.plain(base, item)?;
            self.delta_codec.set_dictionary(dictionary.as_ref())?;
            self.delta_codec.decompress(&stored, raw)?
        } else {
            self.codec.decompress(&stored, raw)?
        };
        if let Some(stats) = &self.stats {
            if stored_len != raw {
                stats.zstd_decodes.fetch_add(1, Ordering::Relaxed);
            }
        }
        ensure!(plain.len() == raw);
        Ok(match &mut self.decoded {
            Some(cache) => cache.insert(id, item, plain, self.stats.as_deref()),
            None => Block::Owned(plain),
        })
    }

    pub fn read_at(&mut self, item_id: usize, offset: usize, len: usize) -> Result<Vec<u8>> {
        let item = &self.index.items[item_id];
        ensure!(
            offset <= item.bytes && len <= item.bytes - offset,
            "invalid read range"
        );
        let recipe = item.recipe as usize;
        let mut block = self.starts[recipe].partition_point(|p| *p <= offset) - 1;
        let mut out = Vec::with_capacity(len);
        while out.len() < len {
            let plain = self.plain(self.index.recipes[recipe][block], item_id)?;
            let plain = plain.as_ref();
            let from = (offset + out.len()) - self.starts[recipe][block];
            let count = (len - out.len()).min(plain.len() - from);
            out.extend_from_slice(&plain[from..from + count]);
            block += 1;
        }
        Ok(out)
    }
}

#[cfg(test)]
mod cache_tests {
    use super::*;

    #[test]
    fn charges_capacity_and_skips_oversized_blocks() {
        let mut cache = DecodeCache::default();
        let stats = DecodeStats::default();
        let oversize = Vec::with_capacity(CACHE_BUDGET);
        assert!(matches!(
            cache.insert(0, 0, oversize, Some(&stats)),
            Block::Owned(_)
        ));
        assert_eq!(cache.entries.len(), 0);
        for id in 0..10 {
            cache.insert(id, 0, vec![0; 1 << 20], Some(&stats));
            assert!(cache.charge <= CACHE_BUDGET);
        }
        assert_eq!(cache.entries.len(), 7);
        assert_eq!(stats.evictions.load(Ordering::Relaxed), 3);
        assert!(cache.get(3, 1, Some(&stats)).is_some());
        cache.insert(10, 0, vec![0; 1 << 20], Some(&stats));
        assert!(cache.get(3, 2, Some(&stats)).is_some());
        assert!(cache.get(4, 0, Some(&stats)).is_none());
        assert_eq!(stats.cross_item_hits.load(Ordering::Relaxed), 2);
    }

    #[test]
    fn malformed_compressed_data_is_never_cached() -> Result<()> {
        use std::io::Write;
        let mut file = tempfile::tempfile()?;
        file.write_all(b"not zstd")?;
        let offset = file.stream_position()?;
        serde_json::to_writer(
            &mut file,
            &serde_json::json!({
                "chunks":[{"offset":0,"stored":8,"raw":32}],
                "recipes":[[0]],
                "items":[{"path":"tree-00/target/invalid","recipe":0,"bytes":32,"sha256":""}]
            }),
        )?;
        file.write_all(&offset.to_le_bytes())?;
        file.write_all(&0u64.to_le_bytes())?;
        file.write_all(MAGIC)?;
        let mut archive = Archive::open(file)?;
        let stats = archive.configure_cache(true, true).unwrap();
        assert!(archive.read_at(0, 0, 32).is_err());
        assert!(archive.read_at(0, 0, 32).is_err());
        assert_eq!(stats.block_loads.load(Ordering::Relaxed), 2);
        assert_eq!(stats.hits.load(Ordering::Relaxed), 0);
        assert_eq!(stats.cache_charge.load(Ordering::Relaxed), 0);
        Ok(())
    }
}
