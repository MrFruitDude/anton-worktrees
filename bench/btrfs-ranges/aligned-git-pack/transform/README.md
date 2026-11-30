# Aligned bases in an existing native Git pack

This Rust research tool transforms one self-contained native SHA-1 pack. The caller selects ordinary, non-delta blob IDs. The transformer reads the selected payloads with native Git, asks the existing aligned writer to encode them, and puts those records first. That keeps the writer's absolute span offsets valid. It copies all other records in native input order. When moving an OFS_DELTA, it writes the same delta against the same base OID as a REF_DELTA. Other records stay byte-identical. No new helper objects are added.

The transformer checks the input checksum, verifies the input index with native Git and checks every object boundary. It verifies the span receipts against the original blob bytes. Before publishing, native Git indexes the output strictly, verifies all object IDs, types, bases and depths, and runs full fsck in a private object store. Publication is atomic and refuses an existing output name. The source pack and index are copied into a private verification area and treated as read-only. The output is a pack. Native Git generates the corresponding index when it is installed.

## Run

```sh
cargo build --release --locked --manifest-path bench/btrfs-ranges/aligned-git-pack/transform/Cargo.toml

aligned-pack-transform original.idx selected-oids.txt /path/to/aligned-pack new.pack > spans.tsv
git -C "$DISPOSABLE_REPOSITORY" index-pack --stdin --strict < new.pack
```

Put one lowercase SHA-1 blob ID per line in `selected-oids.txt`, and keep `original.pack` beside `original.idx`. Supply the existing writer's plain mode. Trusted native Git must be on PATH. The input must contain the object dependencies needed by native strict indexing and fsck. The standalone pack carries neither branch refs nor a reachability policy. Choose IDs from the desired refs when reachability is required.

## Qualification

| Input | Objects | Native deltas retained | Maximum depth | Pack bytes, original → transformed | Index bytes | Transform including validation |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Public T3 fixture | 6,374 | 374 | 5 | 30,962,178 → 37,489,473 | 179,544 | 3.439 s |
| Incompressible siblings, OFS input | 17 | 7 | 1 | 4,214,036 → 4,495,475 | 1,548 | 479 ms |
| Same siblings, REF input | 17 | 7 | 1 | 4,214,154 → 4,495,475 | 1,548 | 462 ms |
| Independent sibling oracle | 12 | 5 | 1 | 4,209,297 → 4,490,618 | 1,408 | 408 ms |

The public fixture retained all 6,374 reachable objects and aligned 7,000,064 bytes across eight selected TypeScript bases. It converted all 374 OFS records to REF while preserving every base edge and depth. The sibling fixture qualified both original encodings, preserved all four revision branches, main and an annotated tag, and aligned one 4 MiB base. The independent sibling oracle retained its five existing REF delta records verbatim. A separate verifier installed each output with native Git, reproduced refs and reachability, compared unselected compressed streams and ran full fsck. It also confirmed failed publication for a corrupt pack, corrupt index, missing or malformed OID, duplicate selection, selected commit or delta, and an existing output. [Raw measurements and counts](results.json) · [Verifier and synthetic fixtures](qualify.py)

The public transform spent about 0.86 s verifying input, 0.39 s decoding and assembling, and 2.18 s validating output. It took 3.25 s CPU. A separate strict Git install took 0.68 s. These are single runs per fixture. Aligned bytes are candidates for physical sharing. This test measures pack and index bytes, not worktree allocation, clone wire size or crossover.

## Limits and next I/O step

The current implementation materializes selected blob bytes in temporary files and copies the aligned writer's prefix into a fresh output file. This preserves logical offset alignment. It does not preserve existing filesystem extent sharing. An extent-preserving route could instead stage the writer's output in the destination directory, keep that inode, replace the header count, truncate the original trailer, append the retained records and write the new digest before atomic publication. To share with actual working files, that route would also need verified OID-to-working-file inputs for the writer. This holdout used the plain writer and did not qualify `--clone-layout`.
