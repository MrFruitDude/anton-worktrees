use crate::source;
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use std::{
    fs::File,
    io::{BufReader, Read, Seek, SeekFrom},
    os::unix::fs::FileExt,
    path::Path,
};
const MAGIC: &[u8; 8] = b"ANTLAB05";
const LEGACY: &[u8; 8] = b"ANTLAB03";
const MAX_FILE: usize = 256 << 20;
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

pub struct Archive {
    file: File,
    pub index: Index,
    starts: Vec<Vec<usize>>,
    codec: zstd::bulk::Decompressor<'static>,
    delta_codec: zstd::bulk::Decompressor<'static>,
}

impl Archive {
    pub fn open(path: &Path) -> Result<Self> {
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

    fn stored_bytes(&self, id: u32) -> Result<Vec<u8>> {
        let chunk = &self.index.chunks[id as usize];
        let mut bytes = vec![0; chunk.stored as usize];
        self.file.read_exact_at(&mut bytes, chunk.offset)?;
        Ok(bytes)
    }

    fn plain(&mut self, id: u32) -> Result<Vec<u8>> {
        let c = &self.index.chunks[id as usize];
        let (raw, stored_len, base) = (c.raw as usize, c.stored as usize, c.base);
        let stored = self.stored_bytes(id)?;
        let plain = if stored_len == raw {
            stored
        } else if let Some(base) = base {
            let dictionary = self.plain(base)?;
            self.delta_codec.set_dictionary(&dictionary)?;
            self.delta_codec.decompress(&stored, raw)?
        } else {
            self.codec.decompress(&stored, raw)?
        };
        ensure!(plain.len() == raw);
        Ok(plain)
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
            let plain = self.plain(self.index.recipes[recipe][block])?;
            let from = (offset + out.len()) - self.starts[recipe][block];
            let count = (len - out.len()).min(plain.len() - from);
            out.extend_from_slice(&plain[from..from + count]);
            block += 1;
        }
        Ok(out)
    }
}
