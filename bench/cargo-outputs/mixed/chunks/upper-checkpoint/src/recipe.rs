use super::{fixed, get32, number32};
use anyhow::{bail, ensure, Result};
use std::{
    collections::HashMap,
    io::{Cursor, Read},
};

const ANCHOR_STEP: usize = 256;
const MATCH_MIN: usize = 32;
const LITERAL_BLOCK: usize = 256 << 10;
const LITERAL: u8 = 0;
const COPY: u8 = 1;
const ZSTD: u8 = 2;

pub(super) struct Piece {
    pub(super) start: usize,
    pub(super) len: usize,
    pub(super) data: Data,
}

pub(super) enum Data {
    Copy(usize),
    Literal(Vec<u8>),
    Compressed(Vec<u8>),
}

fn prefix(before: &[u8], after: &[u8]) -> usize {
    before.iter().zip(after).take_while(|(a, b)| a == b).count()
}

fn key(bytes: &[u8]) -> u64 {
    u64::from_le_bytes(bytes[..8].try_into().unwrap())
}

// The packer already compared every byte of this copy-up to the immutable base.
pub(super) fn write_identity(
    out: &mut Vec<u8>,
    bytes: usize,
    output_limit: usize,
    piece_limit: usize,
) -> Result<usize> {
    let count = usize::from(bytes != 0);
    ensure!(
        count <= piece_limit,
        "checkpoint exceeds recipe reference limit"
    );
    number32(out, count)?;
    if bytes != 0 {
        out.push(COPY);
        number32(out, bytes)?;
        number32(out, 0)?;
    }
    ensure!(out.len() <= output_limit, "checkpoint exceeds size cap");
    Ok(count)
}

pub(super) fn write(
    out: &mut Vec<u8>,
    before: &[u8],
    after: &[u8],
    output_limit: usize,
    piece_limit: usize,
) -> Result<(usize, usize)> {
    let count_offset = out.len();
    number32(out, 0)?;
    ensure!(out.len() <= output_limit, "checkpoint exceeds size cap");
    let mut pieces = 0;
    let mut changed = 0;
    let mut codec = zstd::bulk::Compressor::new(3)?;
    let mut emit = |source: Option<usize>, start: usize, len: usize| -> Result<()> {
        if len == 0 {
            return Ok(());
        }
        if let Some(offset) = source {
            out.push(COPY);
            number32(out, len)?;
            number32(out, offset)?;
            pieces += 1;
        } else {
            for block in after[start..start + len].chunks(LITERAL_BLOCK) {
                let compressed = codec.compress(block)?;
                if compressed.len() + 4 < block.len() {
                    out.push(ZSTD);
                    number32(out, block.len())?;
                    number32(out, compressed.len())?;
                    out.extend_from_slice(&compressed);
                } else {
                    out.push(LITERAL);
                    number32(out, block.len())?;
                    out.extend_from_slice(block);
                }
                pieces += 1;
                changed += block.len();
                ensure!(out.len() <= output_limit, "checkpoint exceeds size cap");
                ensure!(
                    pieces <= piece_limit,
                    "checkpoint exceeds recipe reference limit"
                );
            }
        }
        ensure!(out.len() <= output_limit, "checkpoint exceeds size cap");
        ensure!(
            pieces <= piece_limit,
            "checkpoint exceeds recipe reference limit"
        );
        Ok(())
    };

    // Keep the common ends even when the middle shifts or has no useful anchors.
    let head = prefix(before, after);
    let tail = before[head..]
        .iter()
        .rev()
        .zip(after[head..].iter().rev())
        .take_while(|(a, b)| a == b)
        .count();
    let after_end = after.len() - tail;
    emit(Some(0), 0, head)?;
    if head < after_end {
        // Sample base positions and scan every output position so inserts and deletes
        // can realign the next copied range. Confirm matching bytes before copying.
        let mut anchors = HashMap::new();
        for source in (0..before.len().saturating_sub(MATCH_MIN - 1)).step_by(ANCHOR_STEP) {
            anchors.entry(key(&before[source..])).or_insert(source);
        }
        let mut cursor = head;
        let mut literal = head;
        while after_end - cursor >= MATCH_MIN {
            let same = (before.len().saturating_sub(cursor) >= MATCH_MIN).then_some(cursor);
            let anchor = anchors.get(&key(&after[cursor..])).copied();
            let matched = same.into_iter().chain(anchor).find(|&source| {
                before[source..source + MATCH_MIN] == after[cursor..cursor + MATCH_MIN]
            });
            if let Some(source) = matched {
                let back = before[..source]
                    .iter()
                    .rev()
                    .zip(after[literal..cursor].iter().rev())
                    .take_while(|(a, b)| a == b)
                    .count();
                let end = cursor + prefix(&before[source..], &after[cursor..after_end]);
                let start = cursor - back;
                emit(None, literal, start - literal)?;
                emit(Some(source - back), start, end - start)?;
                cursor = end;
                literal = end;
            } else {
                cursor += 1;
            }
        }
        emit(None, literal, after_end - literal)?;
    }
    emit(Some(before.len() - tail), after_end, tail)?;
    out[count_offset..count_offset + 4].copy_from_slice(&u32::try_from(pieces)?.to_le_bytes());
    Ok((pieces, changed))
}

pub(super) fn read(
    cursor: &mut Cursor<&[u8]>,
    before: usize,
    after: usize,
    references: &mut usize,
) -> Result<Vec<Piece>> {
    let count = get32(cursor)?;
    ensure!(
        count <= *references
            && count <= (cursor.get_ref().len() - cursor.position() as usize) / 6
            && count <= after,
        "invalid recipe count"
    );
    *references -= count;
    let mut pieces = Vec::with_capacity(count);
    let mut start = 0;
    for _ in 0..count {
        let kind = fixed::<1>(cursor)?[0];
        let len = get32(cursor)?;
        ensure!(len > 0 && len <= after - start, "invalid recipe extent");
        let data = match kind {
            COPY => {
                let source = get32(cursor)?;
                ensure!(
                    source <= before && len <= before - source,
                    "invalid copy range"
                );
                Data::Copy(source)
            }
            LITERAL | ZSTD => {
                ensure!(len <= LITERAL_BLOCK, "literal exceeds decoder bound");
                let stored = if kind == ZSTD { get32(cursor)? } else { len };
                ensure!(
                    stored > 0
                        && stored <= len
                        && stored <= cursor.get_ref().len() - cursor.position() as usize,
                    "invalid literal range"
                );
                let mut bytes = vec![0; stored];
                cursor.read_exact(&mut bytes)?;
                if kind == ZSTD {
                    Data::Compressed(bytes)
                } else {
                    Data::Literal(bytes)
                }
            }
            _ => bail!("unknown recipe operation"),
        };
        pieces.push(Piece { start, len, data });
        start += len;
    }
    ensure!(start == after, "recipe size mismatch");
    Ok(pieces)
}

pub(super) fn read_range(
    pieces: &[Piece],
    offset: usize,
    len: usize,
    mut copy: impl FnMut(usize, usize) -> Result<Vec<u8>>,
) -> Result<Vec<u8>> {
    let mut out = Vec::with_capacity(len);
    let first = pieces.partition_point(|piece| piece.start + piece.len <= offset);
    for piece in &pieces[first..] {
        if piece.start >= offset + len || out.len() == len {
            break;
        }
        let start = offset.saturating_sub(piece.start);
        let end = piece.len.min(offset + len - piece.start);
        match &piece.data {
            Data::Copy(source) => out.extend_from_slice(&copy(source + start, end - start)?),
            Data::Literal(bytes) => out.extend_from_slice(&bytes[start..end]),
            Data::Compressed(bytes) => {
                let plain = zstd::bulk::decompress(bytes, piece.len)?;
                ensure!(plain.len() == piece.len, "literal checksum or size failure");
                out.extend_from_slice(&plain[start..end]);
            }
        }
    }
    ensure!(out.len() == len, "incomplete read range");
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn identical_contents_reference_only_the_original_file() {
        for size in [0, 1, 256 << 20] {
            let mut bytes = Vec::new();
            let count = write_identity(&mut bytes, size, 13, 1).unwrap();
            assert_eq!(count, usize::from(size > 0));
            let mut budget = 1;
            let pieces = read(&mut Cursor::new(&bytes[..]), size, size, &mut budget).unwrap();
            assert_eq!(pieces.len(), count);
            if size > 0 {
                assert!(matches!(pieces[0].data, Data::Copy(0)));
                assert_eq!(pieces[0].len, size);
                assert_eq!(budget, 0);
            }
        }
        assert!(write_identity(&mut vec![], 1, 12, 1).is_err());
        assert!(write_identity(&mut vec![], 1, 13, 0).is_err());
    }

    #[test]
    fn empty_output_still_counts_against_the_sidecar_limit() {
        let mut encoded = Vec::new();
        assert!(write(&mut encoded, b"deleted", b"", 3, 128).is_err());
    }

    #[test]
    fn retains_shifted_ranges_and_exact_eof() -> Result<()> {
        let mut state = 27_u32;
        let base = (0..8192)
            .map(|_| {
                state = state.wrapping_mul(1664525).wrapping_add(1013904223);
                (state >> 24) as u8
            })
            .collect::<Vec<_>>();
        let target = [
            &base[..13],
            b"insert",
            &base[13..4000],
            &base[4500..],
            b"append",
        ]
        .concat();
        let mut encoded = Vec::new();
        let (_, literal_bytes) = write(&mut encoded, &base, &target, 1024, 128)?;
        assert_eq!(literal_bytes, 12);
        let plan = read(
            &mut Cursor::new(&encoded),
            base.len(),
            target.len(),
            &mut 128,
        )?;
        for (offset, len) in [(0, target.len()), (9, 48), (3998, 37), (target.len(), 0)] {
            let actual = read_range(&plan, offset, len, |start, len| {
                Ok(base[start..start + len].to_vec())
            })?;
            assert_eq!(actual, target[offset..offset + len]);
        }
        assert!(read(
            &mut Cursor::new(&encoded),
            base.len(),
            target.len() - 1,
            &mut 128
        )
        .is_err());
        Ok(())
    }
}
