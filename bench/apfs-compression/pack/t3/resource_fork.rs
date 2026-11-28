// Single-chunk resource fork from the separately validated APFS probe.
use std::io;

const RESOURCE_FORK_HEADER: usize = 260;
const RESOURCE_FORK_FOOTER: [u8; 50] = [
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x1c, 0, 0x32, 0, 0,
    b'c', b'm', b'p', b'f', 0, 0, 0, 0x0a, 0, 1, 0xff, 0xff, 0, 0, 0, 0, 0, 0, 0, 0,
];

pub const EXTRA_BYTES: usize = RESOURCE_FORK_HEADER + 12 + RESOURCE_FORK_FOOTER.len();

pub fn resource_fork(compressed: &[u8]) -> io::Result<Vec<u8>> {
    let size = RESOURCE_FORK_HEADER + 4 + 8 + compressed.len() + RESOURCE_FORK_FOOTER.len();
    let rsrc_bytes = u32::try_from(size - RESOURCE_FORK_FOOTER.len())
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "resource fork too large"))?;
    let compressed_len = u32::try_from(compressed.len())
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "compressed stream too large"))?;

    let mut fork = vec![0u8; size];
    fork[0..4].copy_from_slice(&0x100u32.to_be_bytes());
    fork[4..8].copy_from_slice(&rsrc_bytes.to_be_bytes());
    fork[8..12].copy_from_slice(&(rsrc_bytes - 256).to_be_bytes());
    fork[12..16].copy_from_slice(&0x32u32.to_be_bytes());
    fork[256..260].copy_from_slice(&(rsrc_bytes - 260).to_be_bytes());
    let block_table = RESOURCE_FORK_HEADER;
    fork[block_table..block_table + 4].copy_from_slice(&1u32.to_le_bytes());
    fork[block_table + 4..block_table + 8].copy_from_slice(&12u32.to_le_bytes());
    fork[block_table + 8..block_table + 12].copy_from_slice(&compressed_len.to_le_bytes());
    let compressed_at = RESOURCE_FORK_HEADER + 4 + 8;
    fork[compressed_at..compressed_at + compressed.len()].copy_from_slice(compressed);
    let footer_at = compressed_at + compressed.len();
    fork[footer_at..].copy_from_slice(&RESOURCE_FORK_FOOTER);
    Ok(fork)
}
