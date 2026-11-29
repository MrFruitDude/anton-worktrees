use anyhow::{ensure, Context, Result};
use sha2::{Digest, Sha256};
use std::{
    fs::File,
    io::{Read, Seek, SeekFrom},
    path::Path,
    time::{Duration, SystemTime},
};

const HEADER: usize = 56;
const ENTRY: usize = 10;
const CHECKSUM: usize = 32;
const MAX_NODES: usize = 100_000;

#[derive(Clone, Copy)]
pub struct Metadata {
    pub mode: u16,
    pub mtime: SystemTime,
}

pub struct Sidecar {
    archive_hash: [u8; 32],
    pub directories: Vec<Metadata>,
    pub files: Vec<Metadata>,
}

fn parent_id(map: &str, id: u32) -> Result<u32> {
    for line in std::fs::read_to_string(map)?.lines() {
        let vals: Vec<u64> = line
            .split_ascii_whitespace()
            .map(str::parse)
            .collect::<Result<_, _>>()?;
        ensure!(vals.len() == 3, "invalid identity mapping");
        if let Some(offset) = u64::from(id)
            .checked_sub(vals[0])
            .filter(|offset| *offset < vals[2])
        {
            return Ok(u32::try_from(vals[1] + offset)?);
        }
    }
    anyhow::bail!("mount identity is unmapped")
}

impl Sidecar {
    pub fn open(path: &Path) -> Result<Self> {
        let mut input = Vec::new();
        let limit = HEADER + ENTRY * MAX_NODES + CHECKSUM;
        File::open(path)?
            .take((limit + 1) as u64)
            .read_to_end(&mut input)?;
        ensure!(
            (HEADER + CHECKSUM..=limit).contains(&input.len()),
            "invalid sidecar length"
        );
        let (bytes, checksum) = input.split_at(input.len() - CHECKSUM);
        ensure!(
            Sha256::digest(bytes).as_slice() == checksum,
            "sidecar checksum mismatch"
        );
        ensure!(&bytes[..8] == b"ANTMETA1", "invalid sidecar format");
        let u32_at = |i| u32::from_le_bytes(bytes[i..i + 4].try_into().unwrap());
        let directories = u32_at(8) as usize;
        let files = u32_at(12) as usize;
        ensure!(
            directories + files <= MAX_NODES
                && bytes.len() == HEADER + ENTRY * (directories + files),
            "invalid sidecar counts"
        );
        let uid = parent_id("/proc/self/uid_map", unsafe { libc::geteuid() })?;
        let gid = parent_id("/proc/self/gid_map", unsafe { libc::getegid() })?;
        ensure!(
            (u32_at(16), u32_at(20)) == (uid, gid),
            "unsupported captured owner or group"
        );
        let mut attrs = Vec::with_capacity(directories + files);
        for raw in bytes[HEADER..].chunks_exact(ENTRY) {
            let mode = u16::from_le_bytes(raw[..2].try_into().unwrap());
            let ns = u64::from_le_bytes(raw[2..].try_into().unwrap());
            ensure!(
                mode & !0o777 == 0 && ns <= i64::MAX as u64,
                "invalid metadata row"
            );
            let mtime = SystemTime::UNIX_EPOCH
                .checked_add(Duration::from_nanos(ns))
                .context("mtime outside supported interval")?;
            attrs.push(Metadata { mode, mtime });
        }
        let files = attrs.split_off(directories);
        Ok(Self {
            archive_hash: bytes[24..56].try_into()?,
            directories: attrs,
            files,
        })
    }

    pub fn verify_archive(&self, archive: &File) -> Result<()> {
        let mut fd = archive.try_clone()?;
        fd.seek(SeekFrom::Start(0))?;
        let mut hash = Sha256::new();
        std::io::copy(&mut fd, &mut hash)?;
        self.verify_digest(&hash.finalize().into())
    }

    pub fn verify_digest(&self, digest: &[u8; 32]) -> Result<()> {
        ensure!(digest == &self.archive_hash, "archive hash mismatch");
        Ok(())
    }
}
