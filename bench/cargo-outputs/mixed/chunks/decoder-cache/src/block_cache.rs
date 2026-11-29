use std::collections::{BTreeSet, HashMap};
use std::sync::Arc;

const MIN_CHARGE: usize = 64;
pub(crate) type Block = Arc<Vec<u8>>;

/// Per immutable archive. Capacity charges the allocation and per-entry overhead.
pub(crate) struct BlockCache {
    capacity: usize,
    charge: usize,
    payload: usize,
    clock: u64,
    entries: HashMap<u32, (u64, Block)>,
    lru: BTreeSet<(u64, u32)>,
}

impl BlockCache {
    pub(crate) fn new(capacity: usize) -> Self {
        Self {
            capacity,
            charge: 0,
            payload: 0,
            clock: 0,
            entries: HashMap::new(),
            lru: BTreeSet::new(),
        }
    }

    pub(crate) fn get(&mut self, id: u32) -> Option<Block> {
        let (stamp, bytes) = self.entries.get_mut(&id)?;
        self.lru.remove(&(*stamp, id));
        self.clock += 1;
        *stamp = self.clock;
        self.lru.insert((*stamp, id));
        Some(Arc::clone(bytes))
    }

    fn cost(bytes: &Block) -> usize {
        bytes.capacity() + MIN_CHARGE
    }

    pub(crate) fn insert(&mut self, id: u32, bytes: &Block) -> u64 {
        let cost = Self::cost(bytes);
        if cost > self.capacity || self.entries.contains_key(&id) {
            return 0;
        }
        let mut evictions = 0;
        while self.charge + cost > self.capacity {
            let (_, victim) = self.lru.pop_first().unwrap();
            let (_, prior) = self.entries.remove(&victim).unwrap();
            self.charge -= Self::cost(&prior);
            self.payload -= prior.len();
            evictions += 1;
        }
        self.clock += 1;
        self.lru.insert((self.clock, id));
        self.entries.insert(id, (self.clock, Arc::clone(bytes)));
        self.charge += cost;
        self.payload += bytes.len();
        evictions
    }

    pub(crate) fn usage(&self) -> (u64, u64) {
        (self.charge as u64, self.payload as u64)
    }
}
