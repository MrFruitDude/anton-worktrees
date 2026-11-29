use super::{Archive, Index};
use anyhow::Result;
use std::rc::Rc;

const CACHE_BUDGET: usize = 24 << 20;
const ENTRY_CHARGE: usize = 64;

enum Slot {
    Uncached,
    Pending,
    Ready(Rc<Vec<u8>>),
}

pub(super) struct CheckCache {
    slots: Vec<Slot>,
}

pub(super) enum Block {
    Owned(Vec<u8>),
    Cached(Rc<Vec<u8>>),
}

impl AsRef<[u8]> for Block {
    fn as_ref(&self) -> &[u8] {
        match self {
            Self::Owned(bytes) => bytes,
            Self::Cached(bytes) => bytes,
        }
    }
}

impl CheckCache {
    pub(super) fn plan(index: &Index) -> Option<Self> {
        // Each distinct referenced recipe is verified exactly once.
        let mut recipes = vec![false; index.recipes.len()];
        let mut uses = vec![0_u64; index.chunks.len()];
        for item in &index.items {
            let recipe = item.recipe as usize;
            if !std::mem::replace(&mut recipes[recipe], true) {
                for &block in &index.recipes[recipe] {
                    uses[block as usize] += 1;
                }
            }
        }
        // Donors always have smaller IDs. Count transitive demand in a single pass.
        for (id, chunk) in index.chunks.iter().enumerate().rev() {
            if let Some(base) = chunk.base {
                uses[base as usize] += uses[id];
            }
        }
        let mut candidates: Vec<_> = (0..uses.len()).filter(|&id| uses[id] > 1).collect();
        if candidates.is_empty() {
            return None;
        }
        candidates.sort_unstable_by_key(|&id| {
            let chunk = &index.chunks[id];
            (std::cmp::Reverse((uses[id], chunk.stored, chunk.raw)), id)
        });

        let metadata = index.chunks.len() * size_of::<Slot>();
        let mut remaining = CACHE_BUDGET.checked_sub(metadata)?;
        let mut slots = Vec::with_capacity(index.chunks.len());
        slots.resize_with(index.chunks.len(), || Slot::Uncached);
        let mut selected = false;
        for id in candidates {
            // Vec capacity is bounded by the declared raw length. Charge its
            // retained bytes and the shared allocation's overhead.
            let charge = index.chunks[id].raw as usize + ENTRY_CHARGE;
            if charge <= remaining {
                remaining -= charge;
                slots[id] = Slot::Pending;
                selected = true;
            }
        }
        selected.then_some(Self { slots })
    }

    pub(super) fn decode(&mut self, archive: &mut Archive, id: u32) -> Result<Block> {
        if let Slot::Ready(bytes) = &self.slots[id as usize] {
            return Ok(Block::Cached(Rc::clone(bytes)));
        }
        let plain = archive.decode_block(id, |archive, donor| self.decode(archive, donor))?;
        if matches!(self.slots[id as usize], Slot::Pending) && plain.capacity() == plain.len() {
            let bytes = Rc::new(plain);
            self.slots[id as usize] = Slot::Ready(Rc::clone(&bytes));
            Ok(Block::Cached(bytes))
        } else {
            Ok(Block::Owned(plain))
        }
    }
}
