use std::{env, fs, path::PathBuf};

fn section<'a>(source: &'a str, start: &str, end: &str) -> &'a str {
    let (_, rest) = source
        .split_once(start)
        .unwrap_or_else(|| panic!("missing {start}"));
    let (body, _) = rest
        .split_once(end)
        .unwrap_or_else(|| panic!("missing {end}"));
    &source[source.len() - rest.len() - start.len()..source.len() - rest.len() + body.len()]
}

fn main() {
    let original = "../delta/src/main.rs";
    println!("cargo:rerun-if-changed={original}");
    let source = fs::read_to_string(original).expect("read the prototype decoder");
    let types = section(
        &source,
        "#[derive(Serialize, Deserialize)]\nstruct Chunk",
        "#[derive(Clone, Copy)]\nenum Policy",
    );
    let archive = section(&source, "struct Archive {", "fn verify(");
    let discard = section(&source, "fn discard_cache(", "// Select content-dependent");
    let generated = format!(
        "use anyhow::{{Context, Result, ensure}};\nuse serde::{{Deserialize, Serialize}};\n\
         use std::{{fs::File, io::{{BufReader, Read, Seek, SeekFrom}}, os::{{fd::AsRawFd, unix::fs::FileExt}}, path::Path}};\n\
         {}\n{}\n{types}\n{discard}\n{archive}",
        section(&source, "const MAGIC:", "const MAX_FILE:"),
        section(&source, "const MAX_FILE:", "#[derive(Deserialize)]"),
    );
    let output = PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("archive.rs");
    fs::write(output, generated).expect("write extracted decoder");
}
