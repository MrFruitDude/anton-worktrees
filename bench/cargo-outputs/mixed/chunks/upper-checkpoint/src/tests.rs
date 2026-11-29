use super::*;

#[test]
fn archive_peer_and_novel_replacements() -> Result<()> {
    let fixture = tempfile::tempdir()?;
    let root = fixture.path();
    let first = b"old";
    let peer = b"peer contents";
    let mut base_bytes = [first.as_slice(), peer.as_slice()].concat();
    let index_offset = base_bytes.len();
    let items = json!([
        {"path":"tree-00/target/replaced","recipe":0,"bytes":first.len(),"sha256":hex(hash(first))},
        {"path":"tree-01/target/peer","recipe":1,"bytes":peer.len(),"sha256":hex(hash(peer))}
    ]);
    base_bytes.extend_from_slice(&serde_json::to_vec(&json!({
        "items":items,
        "recipes":[[0],[1]],
        "chunks":[
            {"offset":0,"stored":first.len(),"raw":first.len()},
            {"offset":first.len(),"stored":peer.len(),"raw":peer.len()}
        ]
    }))?);
    number64(&mut base_bytes, index_offset);
    number64(&mut base_bytes, 0);
    base_bytes.extend_from_slice(b"ANTLAB05");
    let base = root.join("base");
    fs::write(&base, base_bytes)?;
    let upper = root.join("layers");
    let upper_file = upper.join("upper-00/replaced");
    fs::create_dir_all(upper_file.parent().unwrap())?;
    let manifest = root.join("manifest.json");
    let stage = |bytes: &[u8]| -> Result<()> {
        fs::write(&upper_file, bytes)?;
        fs::set_permissions(&upper_file, fs::Permissions::from_mode(0o644))?;
        let expected = json!([{
            "path":"tree-00/target/replaced",
            "before":hex(hash(first)),
            "after":hex(hash(bytes)),
            "bytes":first.len(),
            "after_bytes":bytes.len()
        }]);
        fs::write(&manifest, serde_json::to_vec(&expected)?)?;
        Ok(())
    };

    stage(peer)?;
    let side = root.join("peer");
    pack(&base, &upper, &manifest, &side, PackMode::Automatic)?;
    let forced = root.join("forced-v2");
    pack(&base, &upper, &manifest, &forced, PackMode::Recipes)?;
    assert_eq!(&fs::read(&forced)?[..8], RECIPE_MAGIC);
    assert_eq!(
        ReadView::open(&base, &forced)?.read(0, 0, peer.len())?,
        peer
    );

    let mut cached_peer = ReadView::open(&base, &side)?;
    let stats = cached_peer.configure_block_cache(true, true).unwrap();
    assert_eq!(cached_peer.read(0, 0, peer.len())?, peer);
    assert_eq!(cached_peer.read(1, 0, peer.len())?, peer);
    assert_eq!(stats.hits.load(std::sync::atomic::Ordering::Relaxed), 1);

    let mut encoded = fs::read(&side)?;
    assert_eq!(&encoded[..8], PEER_MAGIC);
    let mut view = ReadView::open(&base, &side)?;
    assert_eq!(view.entries().next().unwrap().1, peer.len());
    assert_eq!(view.read(0, 3, 6)?, peer[3..9]);
    assert_eq!(view.read(0, peer.len(), 0)?, b"");
    assert!(view.read(0, peer.len(), 1).is_err());
    restore(&base, &side, &root.join("restored"), true)?;
    assert_eq!(
        fs::read(root.join("restored/tree-00/target/replaced"))?,
        peer
    );

    // Rebind the checksum after changing the donor ID so decoding must check the ID.
    let trailer = encoded.len() - 32;
    encoded[trailer - 4..trailer].copy_from_slice(&u32::MAX.to_le_bytes());
    let checksum = hash(&encoded[..trailer]);
    encoded[trailer..].copy_from_slice(&checksum);
    fs::write(&side, encoded)?;
    let failure = ReadView::open(&base, &side)
        .err()
        .context("accepted invalid peer")?;
    assert_eq!(failure.to_string(), "unknown peer item id");

    let novel = b"unseen bytes";
    stage(novel)?;
    let side = root.join("novel");
    pack(&base, &upper, &manifest, &side, PackMode::Automatic)?;
    assert_eq!(&fs::read(&side)?[..8], RECIPE_MAGIC);
    let control = root.join("novel-v2");
    pack(&base, &upper, &manifest, &control, PackMode::Recipes)?;
    assert_eq!(fs::read(&side)?, fs::read(control)?);
    assert_eq!(
        ReadView::open(&base, &side)?.read(0, 0, novel.len())?,
        novel
    );
    let mut cached_novel = ReadView::open(&base, &side)?;
    cached_novel.configure_block_cache(true, false);
    assert_eq!(cached_novel.read(0, 2, 4)?, novel[2..6]);
    assert_eq!(cached_novel.read(0, novel.len(), 0)?, b"");

    stage(b"")?;
    let empty = root.join("empty");
    pack(&base, &upper, &manifest, &empty, PackMode::Automatic)?;
    let mut cached_empty = ReadView::open(&base, &empty)?;
    cached_empty.configure_block_cache(true, false);
    assert_eq!(cached_empty.read(0, 0, 0)?, b"");
    assert!(cached_empty.read(0, 0, 1).is_err());
    Ok(())
}
