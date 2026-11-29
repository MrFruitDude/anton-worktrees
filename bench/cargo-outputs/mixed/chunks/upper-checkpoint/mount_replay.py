"""Quiescent handoff of the edited corpus to an immutable checkpoint-aware FUSE lower."""
from contextlib import contextmanager
import hashlib
import mmap
import os
from pathlib import Path
import socket
import statistics
import subprocess
import time


@contextmanager
def mount_lower(compare,binary,archive,sidecar,path,sock,extra_args=()):
    start=time.monotonic()
    child=subprocess.Popen([binary,archive,sidecar,path,sock,"--no-open",*extra_args],stdout=subprocess.DEVNULL)
    try:
        deadline=time.monotonic()+15
        while not os.path.ismount(path):
            assert child.poll() is None and time.monotonic()<deadline,"checkpoint FUSE start failed"
            time.sleep(.005)
        yield (time.monotonic()-start)*1000
    finally:
        if os.path.ismount(path):
            compare.command("umount",path)
        elif child.poll() is None:
            child.terminate()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
            raise


def telemetry(sock):
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        import json
        s.settimeout(2)
        s.connect(str(sock))
        with s.makefile("rb") as f:
            return json.loads(f.readline())


def range_read(path,offset):
    fd=os.open(path,os.O_RDONLY)
    try:
        return os.pread(fd,4096,offset)
    finally:
        os.close(fd)


def link_consumer(compare,trees,rows,edits,root):
    options=[r for r in rows if Path(r[1]).name.startswith("libzerocopy-")
             and r[1].endswith(".rlib") and (r[0],r[1]) not in edits]
    options.sort(key=lambda r:("release" not in r[1],r[1],r[0]))
    assert options,"no unmodified zerocopy dependency"
    i,relative,record,_=options[0]
    source=trees[i]/relative
    assert compare.digest(source)==record["sha256"]
    version=compare.command("rustc","-V")
    rs=root/"native-consumer.rs"
    exe=root/"native-consumer"
    rs.write_text('use zerocopy::IntoBytes; fn main(){println!("{}",[98u8,99].as_bytes()[0]);}\n')
    start=time.monotonic()
    compiler=subprocess.run(["rustc",str(rs),"--edition=2021","--extern",f"zerocopy={source}",
                             "-L",f"dependency={source.parent}","-o",str(exe)],
                            capture_output=True,text=True,timeout=30)
    elapsed=time.monotonic()-start
    result=dict(compiler=version,elapsed_s=elapsed,artifact=relative,artifact_sha256=record["sha256"],
                merged_worktree=i,exit_code=compiler.returncode)
    if compiler.returncode:
        result["diagnostic"]=compiler.stderr.replace(str(root),"<lab>")[:800]
    else:
        result["consumer_output"]=compare.command(exe)
        assert result["consumer_output"]=="98"
    return result


def exercise(compare, binary, archive, sidecar, lower, layers, store, trees, rows, edits, root, allocation):
    assert not layers.exists() and not os.path.ismount(lower)
    assert all(not os.path.ismount(t/"target") for t in trees)
    assert not (root/"restored").exists()
    layers.mkdir()
    result={}
    sock=root/"checkpoint.sock"
    with mount_lower(compare,binary,archive,sidecar,lower,sock) as startup:
        result["fuse_startup_ms_including_base_digest"]=startup
        overlay_start=time.monotonic()
        with compare.connect(layers,trees,lower):
            result["mount_12_overlays_ms"]=(time.monotonic()-overlay_start)*1000
            i,rel,rec,_=next(r for r in rows if (r[0],r[1]) in edits and r[2]["bytes"]>=8192)
            merged=trees[i]/rel
            relative_lower=lower/f"tree-{i:02}"/rel
            offset=4096-17
            before=time.monotonic_ns()
            first=range_read(merged,offset)
            result["first_post_mount_open_pread_4k_us"]=(time.monotonic_ns()-before)/1000
            assert len(first)==4096 and first==range_read(relative_lower,offset)
            warm=[]
            for _ in range(128):
                before=time.monotonic_ns()
                read=range_read(merged,offset)
                warm.append((time.monotonic_ns()-before)/1000)
                assert read==first
            result["warm_same_range_us"]=dict(p50=statistics.median(warm),p95=sorted(warm)[121])
            with merged.open("rb") as handle,mmap.mmap(handle.fileno(),0,access=mmap.ACCESS_READ) as view:
                assert bytes(view[offset:offset+4096])==first
                assert hashlib.sha256(view).hexdigest()==edits[(i,rel)]
            result["mmap_verified_cross_page"]=True
            verify_start=time.monotonic()
            assert compare.verify(rows,trees,edits)==1480
            result["initial_hashes_verified"]=1480
            result["git_worktree_statuses_clean"]=len(trees)
            result["first_full_verify_s"]=time.monotonic()-verify_start
            result["normal_rustc_extern_link"]=link_consumer(compare,trees,rows,edits,root)
            result["empty_writable_layer_host_allocation"]=allocation(layers)
            assert result["empty_writable_layer_host_allocation"]["regular_files"]==0
        result["empty_uppers_btrfs_capacity_all_layers"]=compare.capacity(store,root)
        result["empty_uppers_ext4_all_layers"]=allocation(store)

        by_content={}
        for j,rel,record,_ in rows:
            by_content.setdefault((rel,record["sha256"]),[]).append((j,record))
        pair=next((rel,members) for (rel,_),members in by_content.items()
                  if len(members)>=2 and members[0][1]["bytes"]>=8192
                  and members[0][1]["bytes"]<=1<<20 and (members[0][0],rel) in edits)
        rel,members=pair
        i,j=members[0][0],members[1][0]
        selected=trees[i]/rel
        sibling=trees[j]/rel
        lower_file=lower/f"tree-{i:02}"/rel
        selected_prior=edits[(i,rel)]
        sibling_prior=edits.get((j,rel),members[1][1]["sha256"])
        new_edits=edits.copy()
        with compare.connect(layers,trees,lower):
            assert compare.digest(selected)==selected_prior and compare.digest(sibling)==sibling_prior
            with selected.open("r+b") as f:
                f.seek(4097)
                original=f.read(1)
                f.seek(4097)
                f.write(bytes([original[0]^8]))
                f.flush()
                os.fsync(f.fileno())
            new_hash=compare.digest(selected)
            assert new_hash!=selected_prior and compare.digest(sibling)==sibling_prior
            assert compare.digest(lower_file)==selected_prior
            new_edits[(i,rel)]=new_hash
        result["after_private_write_btrfs_capacity"]=compare.capacity(store,root)
        result["after_private_write_ext4_all_layers"]=allocation(store)
        result["single_new_native_copy_up"]=allocation(layers)
        assert result["single_new_native_copy_up"]["regular_files"]==1
        with compare.connect(layers,trees,lower):
            start=time.monotonic()
            assert compare.verify(rows,trees,new_edits)==1480
            assert compare.digest(sibling)==sibling_prior and compare.digest(lower_file)==selected_prior
            result["reattach_verify_s"]=time.monotonic()-start
            result["reattached_hashes_verified"]=1480
            result["private_edit_persisted_and_lower_sibling_unchanged"]=True
            result["daemon_counters"]=telemetry(sock)
            assert result["daemon_counters"]["decode_errors"]==0
    assert not os.path.ismount(lower) and all(not os.path.ismount(t/"target") for t in trees)
    result["clean_quiescent_stop"]=True
    return result
