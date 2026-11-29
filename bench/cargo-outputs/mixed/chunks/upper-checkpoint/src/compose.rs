use super::{
    auto_capture::unsupported, bound_archive, hash, number32, put, read_records, Archive, Patch,
    MAX_RECIPE_PIECES, METADATA_MAGIC, PEER_METADATA_MAGIC, RECIPE_SIDE_MAX,
};
use anyhow::Result;
use std::{collections::BTreeMap, path::Path};

struct Record {
    bytes: Vec<u8>,
    pieces: usize,
    peer: bool,
}

fn records(sidecar: &Path, digest: [u8; 32], archive: &Archive) -> Result<Vec<(usize, Record)>> {
    read_records(sidecar, digest, archive, |entry, wire| {
        if entry.metadata.is_none() {
            return Err(unsupported("earlier checkpoint lacks edit metadata"));
        }
        let (pieces, peer) = match entry.patch {
            Patch::Recipe(parts) => (parts.len(), false),
            Patch::Peer(_) => (0, true),
            Patch::Fixed(_) => anyhow::bail!("checkpoint lacks a metadata recipe"),
        };
        Ok((
            entry.item,
            Record {
                bytes: wire.to_vec(),
                pieces,
                peer,
            },
        ))
    })
}

pub(super) fn compose(base: &Path, previous: &Path, delta: &Path, output: &Path) -> Result<()> {
    let (digest, archive) = bound_archive(base)?;
    combine(digest, &archive, previous, delta, output)
}

pub(super) fn combine(
    digest: [u8; 32],
    archive: &Archive,
    previous: &Path,
    delta: &Path,
    output: &Path,
) -> Result<()> {
    let mut entries: BTreeMap<_, _> = records(previous, digest, archive)?.into_iter().collect();
    for (id, record) in records(delta, digest, archive)? {
        // All source references point into the immutable base, including peer references.
        // A newer edit to the same file replaces its entire old recipe and attributes.
        entries.insert(id, record);
    }

    let record_bytes = entries
        .values()
        .map(|entry| entry.bytes.len())
        .sum::<usize>();
    let piece_count = entries.values().map(|entry| entry.pieces).sum::<usize>();
    let total_bytes = 76 + record_bytes;
    if total_bytes > RECIPE_SIDE_MAX || piece_count > MAX_RECIPE_PIECES {
        return Err(unsupported("combined checkpoint exceeds format limits"));
    }
    let magic = if entries.values().any(|entry| entry.peer) {
        PEER_METADATA_MAGIC
    } else {
        METADATA_MAGIC
    };
    let mut bytes = Vec::with_capacity(total_bytes);
    bytes.extend_from_slice(magic);
    bytes.extend_from_slice(&digest);
    number32(&mut bytes, entries.len())?;
    for entry in entries.into_values() {
        bytes.extend_from_slice(&entry.bytes);
    }
    bytes.extend_from_slice(&hash(&bytes));
    put(output, &bytes)
}
