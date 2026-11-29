//! Trusted-fixture probe. The production archive parser has separate bounds checks.
use ruzstd::decoding::{BlockDecodingStrategy, Dictionary, FrameDecoder};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{env, fs, path::Path};
#[cfg(feature = "zstandard")]
use zstandard::{DecoderOptions, decode_all_with_dict_and_options, decode_all_with_options};

const FORMATTED: [u8; 4] = [0x37, 0xa4, 0x30, 0xec];

fn number(value: &Value) -> usize {
    usize::try_from(value.as_u64().unwrap()).unwrap()
}

struct RustDecoder {
    independent: FrameDecoder,
    donor: FrameDecoder,
}

impl RustDecoder {
    fn new(global_dict: &[u8]) -> Self {
        let mut independent = FrameDecoder::new();
        let mut donor = FrameDecoder::new();
        independent.set_max_window_size(128 << 20);
        donor.set_max_window_size(128 << 20);
        if !global_dict.is_empty() {
            let dict = Dictionary::decode_dict(global_dict).unwrap();
            independent.add_dict(dict).unwrap();
        }
        Self { independent, donor }
    }

    fn decode(
        &mut self,
        mut frame: &[u8],
        donor: Option<&[u8]>,
        raw: usize,
    ) -> Result<Vec<u8>, String> {
        let raw_donor = donor.is_some_and(|bytes| !bytes.starts_with(&FORMATTED));
        let decoder = if let Some(bytes) = donor {
            let dictionary = if raw_donor {
                Dictionary {
                    id: 1,
                    fse: Default::default(),
                    huf: Default::default(),
                    dict_content: bytes.to_vec(),
                    offset_hist: [1, 4, 8],
                }
            } else {
                Dictionary::decode_dict(bytes).map_err(|error| format!("{error:?}"))?
            };
            self.donor
                .add_dict(dictionary)
                .map_err(|error| format!("{error:?}"))?;
            &mut self.donor
        } else {
            &mut self.independent
        };
        decoder
            .init(&mut frame)
            .map_err(|error| format!("{error:?}"))?;
        if raw_donor {
            decoder
                .force_dict(1)
                .map_err(|error| format!("{error:?}"))?;
        }
        decoder
            .decode_blocks(&mut frame, BlockDecodingStrategy::All)
            .map_err(|error| format!("{error:?}"))?;
        assert!(decoder.is_finished() && frame.is_empty());
        let decoded = decoder.collect().unwrap();
        assert_eq!(decoded.len(), raw);
        Ok(decoded)
    }
}

struct Fixture<'a> {
    body: &'a [u8],
    global_dict: &'a [u8],
    chunks: &'a [Value],
}

impl Fixture<'_> {
    fn decode(
        &self,
        id: usize,
        mut rust_decoder: Option<&mut RustDecoder>,
        depth: usize,
    ) -> Result<Vec<u8>, String> {
        assert!(depth <= 2);
        let block = &self.chunks[id];
        let (offset, stored, raw) = (
            number(&block["offset"]),
            number(&block["stored"]),
            number(&block["raw"]),
        );
        let frame = &self.body[offset..offset + stored];
        if stored == raw {
            return Ok(frame.to_vec());
        }
        let donor;
        let dict = if let Some(base) = block.get("b") {
            let donor_id = number(base);
            assert!(donor_id < id);
            donor = self.decode(donor_id, rust_decoder.as_deref_mut(), depth + 1)?;
            donor.as_slice()
        } else {
            self.global_dict
        };
        if let Some(decoder) = rust_decoder {
            let donor = block.get("b").map(|_| dict);
            return decoder.decode(frame, donor, raw);
        }
        #[cfg(feature = "zstandard")]
        {
            let options = DecoderOptions {
                max_output_size: Some(raw),
                single_frame: true,
                ..Default::default()
            };
            let decoded = if dict.is_empty() {
                decode_all_with_options(frame, options)
            } else {
                decode_all_with_dict_and_options(frame, dict, options)
            }
            .map_err(|error| format!("{error:?}"))?;
            assert_eq!(decoded.len(), raw);
            Ok(decoded)
        }
        #[cfg(not(feature = "zstandard"))]
        Err("secondary codec disabled".into())
    }
}

fn check_all(fixture: &Fixture<'_>, index: &Value, inventory: &Path) {
    use std::collections::BTreeMap;

    let manifest: Value = serde_json::from_slice(&fs::read(inventory).unwrap()).unwrap();
    let mut expected = BTreeMap::new();
    for (tree, group) in manifest["groups"].as_array().unwrap().iter().enumerate() {
        for (relative, record) in group["files"].as_object().unwrap() {
            assert!(
                expected
                    .insert(
                        format!("tree-{tree:02}/{relative}"),
                        (number(&record["bytes"]), record["sha256"].as_str().unwrap()),
                    )
                    .is_none()
            );
        }
    }
    let recipes = index["recipes"].as_array().unwrap();
    let mut verified = BTreeMap::new();
    let mut decoder = RustDecoder::new(fixture.global_dict);
    let items = index["items"].as_array().unwrap();
    for item in items {
        let path = item["path"].as_str().unwrap();
        let recipe = number(&item["recipe"]);
        let (size, digest) = verified.entry(recipe).or_insert_with(|| {
            let mut hash = Sha256::new();
            let mut size = 0;
            for block in recipes[recipe].as_array().unwrap() {
                let id = number(block);
                let content = fixture
                    .decode(id, Some(&mut decoder), 0)
                    .unwrap_or_else(|error| panic!("recipe {recipe} block {id}: {error}"));
                size += content.len();
                hash.update(&content);
            }
            (size, format!("{:x}", hash.finalize()))
        });
        assert_eq!((*size, digest.as_str()), expected.remove(path).unwrap());
        assert_eq!(*size, number(&item["bytes"]));
        assert_eq!(digest.as_str(), item["sha256"].as_str().unwrap());
    }
    assert!(expected.is_empty());
    println!(
        "{}",
        serde_json::json!({"files_verified": items.len(), "recipes_verified": verified.len()})
    );
}

fn main() {
    let mut args = env::args().skip(1);
    let path = args.next().expect("archive path");
    let name = Path::new(&path).file_name().unwrap().to_string_lossy();
    let bytes = fs::read(&path).unwrap();
    let trailer = &bytes[bytes.len() - 24..];
    let index_at = u64::from_le_bytes(trailer[..8].try_into().unwrap()) as usize;
    let dict_len = u64::from_le_bytes(trailer[8..16].try_into().unwrap()) as usize;
    let index: Value = serde_json::from_slice(&bytes[index_at..bytes.len() - 24]).unwrap();
    let fixture = Fixture {
        body: &bytes[..index_at],
        global_dict: &bytes[..dict_len],
        chunks: index["chunks"].as_array().unwrap(),
    };
    let version = std::str::from_utf8(&trailer[16..]).unwrap();
    assert!(matches!(version, "ANTLAB03" | "ANTLAB05"));
    let mode = args.next().unwrap_or_else(|| "0".into());
    if mode == "--all" {
        check_all(
            &fixture,
            &index,
            Path::new(&args.next().expect("inventory path")),
        );
        return;
    }
    let id: usize = mode.parse().unwrap();
    let item = &index["items"][id];
    let recipe = index["recipes"][number(&item["recipe"])]
        .as_array()
        .unwrap();
    for ruzstd in [false, true] {
        if !ruzstd && !cfg!(feature = "zstandard") {
            continue;
        }
        let implementation = if ruzstd { "ruzstd" } else { "zstandard" };
        let mut rust_decoder = ruzstd.then(|| RustDecoder::new(fixture.global_dict));
        let mut hash = Sha256::new();
        let mut decoded = 0;
        let mut failures = 0;
        for block in recipe {
            match fixture.decode(number(block), rust_decoder.as_mut(), 0) {
                Ok(content) => {
                    hash.update(&content);
                    decoded += content.len();
                }
                Err(error) => {
                    if failures == 0 {
                        eprintln!("{name} {implementation}: first decode error: {error}");
                    }
                    failures += 1;
                }
            }
        }
        let digest = format!("{:x}", hash.finalize());
        let matched =
            failures == 0 && item["sha256"] == digest && decoded == number(&item["bytes"]);
        println!(
            "{name} {version} {implementation} item={id} dict_bytes={dict_len} blocks={} failed={failures} hash_match={matched} {digest}",
            recipe.len()
        );
        assert!(matched);
    }
}
