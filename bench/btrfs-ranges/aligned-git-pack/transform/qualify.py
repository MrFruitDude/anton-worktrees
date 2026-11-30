#!/usr/bin/env python3
"""Independently check transformed pack streams, graphs and Git object stores."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import subprocess
import tempfile
import time


def git(repo, *args, **kwargs):
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, **kwargs).stdout


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load_graph(repo, idx):
    result = {}
    for line in git(repo, "verify-pack", "-v", idx).decode().splitlines():
        parts = line.split()
        if len(parts[0]) != 40:
            continue
        oid, kind, _, packed, offset, *edge = parts
        result[oid] = (kind, int(offset), int(packed), (int(edge[0]), edge[1]) if edge else None)
    return result


def write_native_pack(repo, directory, *, ofs):
    directory.mkdir()
    refs = git(repo, "for-each-ref", "--format=%(objectname)")
    args = ["pack-objects", "--stdout", "--revs", "--window=50", "--depth=50"]
    if ofs:
        args.append("--delta-base-offset")
    raw = git(repo, *args, input=refs)
    pack = directory / "native.pack"
    pack.write_bytes(raw)
    git(repo, "index-pack", pack)
    return pack.with_suffix(".idx")


def sibling_fixture(root):
    repo = root / "siblings"
    repo.mkdir()
    git(repo, "init", "-qb", "main", "--object-format=sha1")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    rng = random.Random(640)
    base = rng.randbytes(4 << 20)
    asset = repo / "asset.bin"
    asset.write_bytes(base)
    (repo / "README").write_text("Sibling test fixture\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Base")
    for n in range(4):
        git(repo, "switch", "-qc", f"revision-{n}", "main")
        changed = bytearray(base)
        at = (n + 1) * 128 * 1024
        changed[at:at + 4096] = rng.randbytes(4096)
        asset.write_bytes(changed)
        git(repo, "commit", "-qam", f"Revision {n}")
    git(repo, "tag", "-am", "Benchmark tag", "fixture-tag")
    return repo


def install(repo, pack):
    repo.mkdir()
    git(repo, "init", "-q", "--bare", "--object-format=sha1", "-b", "main")
    with pack.open("rb") as stream:
        hash_ = git(repo, "index-pack", "--stdin", "--strict", stdin=stream).decode().split()[-1]
    return repo / "objects" / "pack" / f"pack-{hash_}.idx"


def compressed_stream(record):
    tag = (record[0] >> 4) & 7
    cursor = 0
    while record[cursor] & 128:
        cursor += 1
    cursor += 1
    if tag == 6:
        while record[cursor] & 128:
            cursor += 1
        cursor += 1
    elif tag == 7:
        cursor += 20
    return record[cursor:]


def measure(cmd, env):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.perf_counter_ns()
    result = subprocess.run(cmd, env=env, check=True, capture_output=True)
    elapsed = (time.perf_counter_ns() - started) / 1e6
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = ((after.ru_utime-before.ru_utime)+(after.ru_stime-before.ru_stime))*1000
    return result, elapsed, cpu


def benchmark(args, root, label, repo, native, selected):
    original = load_graph(repo, native)
    source = native.with_suffix(".pack")
    before = {path.suffix:digest(path) for path in (source,native)}
    if not selected:
        bases = [(oid, packed) for oid,(kind,_,packed,edge) in original.items() if kind=="blob" and not edge]
        if label=="public-t3":
            typescript = {}
            for raw in git(repo, "ls-tree", "-lrz", "main").split(b"\0"):
                if raw.endswith((b".ts", b".tsx")):
                    header, _ = raw.split(b"\t", 1)
                    _, kind, oid, size = header.split()
                    if kind == b"blob":
                        typescript[oid.decode()] = int(size)
            base_ids = set(oid for oid, _ in bases) & typescript.keys()
            ranked = [(oid, typescript[oid]) for oid in base_ids]
            selected = [oid for oid,_ in sorted(ranked,key=lambda row:(-row[1],row[0]))[:8]]
        else:
            references = {value[3][1] for value in original.values() if value[3]}
            selected = [max(((oid, packed) for oid,packed in bases if oid in references), key=lambda row: row[1])[0]]
    assert selected and all(original[oid][0]=="blob" and original[oid][3] is None for oid in selected)
    manifest = root / "selected.txt"
    manifest.write_text("\n".join(selected)+"\n")
    target = root / "result.pack"
    env = {**os.environ, "TMPDIR":str(root)}
    inv = [args.transform,native,manifest,args.writer,target]
    result, elapsed, cpu = measure(inv,env)
    protocol = {k:int(v) for k,v in (value.split("=") for value in result.stderr.decode().split())}
    start = time.perf_counter_ns()
    restored = root / "restored"
    idx = install(restored,target)
    restore_install_ms = (time.perf_counter_ns()-start)/1e6
    refs = git(repo,"for-each-ref","--format=update %(refname) %(objectname)")
    git(restored,"update-ref","--stdin",input=refs)
    assert git(restored,"for-each-ref","--format=update %(refname) %(objectname)")==refs
    git(restored,"fsck","--full","--no-reflogs")
    before_reachable = {line.split()[0] for line in git(repo,"rev-list","--objects","--all").splitlines()}
    after_reachable = {line.split()[0] for line in git(restored,"rev-list","--objects","--all").splitlines()}
    assert before_reachable==after_reachable
    transformed = load_graph(restored,idx)
    comparable = lambda graph:{oid:(row[0],row[3]) for oid,row in graph.items()}
    assert comparable(original)==comparable(transformed)
    old_data, new_data = source.read_bytes(),target.read_bytes()
    ofs = ref = deltas = largest_depth = 0
    for oid,(kind,offset,size,edge) in original.items():
        if edge:
            deltas += 1
            largest_depth = max(largest_depth,edge[0])
        if oid in selected:
            continue
        _,new_offset,new_size,_ = transformed[oid]
        old = old_data[offset:offset+size]
        new = new_data[new_offset:new_offset+new_size]
        tag = (old[0]>>4)&7
        if tag==6:
            ofs += 1
            assert (new[0]>>4)&7==7 and compressed_stream(old)==compressed_stream(new)
        else:
            ref += tag==7
            assert old==new
    assert ofs==protocol["ofs_converted"] and ofs+ref==deltas
    if label=="sibling-ofs":
        assert ofs>=4 and deltas>=4
    if label=="sibling-ref":
        assert ofs==0 and ref>=4
    assert before=={path.suffix:digest(path) for path in (source,native)}
    buffers={}
    total=0
    for line in result.stdout.decode().splitlines():
        oid,pos,offset,length = line.split("\t")
        assert oid in selected
        if oid not in buffers:
            buffers[oid]=git(repo,"cat-file","blob",oid)
        p,o,n = map(int,(pos,offset,length))
        assert new_data[p:p+n]==buffers[oid][o:o+n] and n%4096==p%4096==o%4096==0
        total += n
    assert total > 0
    before_output=digest(target)
    rejection=[]
    for name,contents in (
        ("duplicate",selected[0]+"\n"+selected[0]+"\n"),
        ("absent","0"*40+"\n"),
        ("non_blob",next(oid for oid,row in original.items() if row[0]=="commit")+"\n"),
        ("malformed","not-an-oid\n"),
    ):
        rejected = root / (name+".pack")
        selection = root / (name+".txt")
        selection.write_text(contents)
        run=subprocess.run([args.transform,native,selection,args.writer,rejected],env=env,capture_output=True)
        assert run.returncode and not run.stdout and not rejected.exists()
        rejection.append(name)
    if deltas:
        delta = root / "delta.txt"
        delta.write_text(next(oid for oid,row in original.items() if row[3])+"\n")
        rejected=root/"delta.pack"
        run=subprocess.run([args.transform,native,delta,args.writer,rejected],env=env,capture_output=True)
        assert run.returncode and not run.stdout and not rejected.exists()
        rejection.append("delta")
    broken=root/"broken"
    broken.mkdir()
    broken_idx=broken/"malformed.idx"
    broken_idx.write_bytes(native.read_bytes())
    broken_idx.with_suffix(".pack").write_bytes(old_data[:-1]+bytes([old_data[-1]^1]))
    invalid_output=root/"invalid.pack"
    run=subprocess.run([args.transform,broken_idx,manifest,args.writer,invalid_output],env=env,capture_output=True)
    assert run.returncode and not run.stdout and not invalid_output.exists()
    rejection.append("corrupt_pack")
    malformed_index = broken / "malformed-index.idx"
    index_data = native.read_bytes()
    malformed_index.write_bytes(index_data[:-1] + bytes([index_data[-1] ^ 1]))
    malformed_index.with_suffix(".pack").write_bytes(old_data)
    run = subprocess.run([args.transform, malformed_index, manifest, args.writer, invalid_output],
                         env=env, capture_output=True)
    assert run.returncode and not run.stdout and not invalid_output.exists()
    rejection.append("corrupt_index")
    run=subprocess.run(inv,env=env,capture_output=True)
    assert run.returncode and not run.stdout and digest(target)==before_output
    rejection.append("existing_output")

    return dict(fixture=label, native_pack_bytes=source.stat().st_size,
                native_index_bytes=native.stat().st_size, transformed_pack_bytes=target.stat().st_size,
                transformed_index_bytes=idx.stat().st_size, objects=len(original), delta_count=deltas,
                maximum_delta_depth=largest_depth, ofs_delta_records_converted=ofs,
                ref_delta_records_preserved=ref, refs=len(refs.splitlines()), reachable_objects=len(after_reachable),
                selected_blobs=selected, aligned_bytes=total, transformation_wall_ms=elapsed,
                transformation_cpu_ms=cpu, separate_native_install_ms=restore_install_ms,
                internal_stages=protocol,input_unchanged=True,native_graph_and_streams_verified=True,
                fail_closed_controls=rejection)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("transform","writer","bundle","scratch","output"):
        parser.add_argument("--"+name,required=True,type=Path)
    parser.add_argument("--oracle",type=Path)
    args=parser.parse_args()
    for name in ("transform","writer","bundle"):
        setattr(args,name,getattr(args,name).resolve(strict=True))
    assert digest(args.bundle)=="a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"
    report=dict(status="RUNNING", transform_sha256=digest(args.transform), writer_sha256=digest(args.writer),
                git=subprocess.check_output(["git","--version"],text=True).strip(),fixtures=[])
    with tempfile.TemporaryDirectory(prefix="pack-transform-",dir=args.scratch) as folder:
        base=Path(folder)
        t3=base/"t3"
        t3.mkdir()
        git(base,"clone","-q","--bare",args.bundle,t3)
        assert git(t3,"rev-parse","main^{tree}").decode().strip()=="b9fd7825cf27b09c946322d8f54d52884813154b"
        t3_idx, = (t3/"objects/pack").glob("*.idx")
        siblings=sibling_fixture(base)
        fixtures=[("public-t3",t3,t3_idx,[]),
                  ("sibling-ofs",siblings,write_native_pack(siblings,base/ "ofs-input",ofs=True),[]),
                  ("sibling-ref",siblings,write_native_pack(siblings,base/ "ref-input",ofs=False),[])]
        if args.oracle:
            control=json.loads((args.oracle/"blobs.json").read_text())
            fixtures.append(("independent-oracle",args.oracle/"repo",args.oracle/"native.idx",
                             [control["reachable_base"]]))
        for label,repo,native,selected in fixtures:
            print(label,flush=True)
            directory=base/label
            directory.mkdir()
            report["fixtures"].append(benchmark(args,directory,label,repo,native,selected))
            args.output.write_text(json.dumps(report,indent=2)+"\n")
    report["status"]="COMPLETE"
    args.output.write_text(json.dumps(report,indent=2)+"\n")


if __name__=="__main__":
    main()
