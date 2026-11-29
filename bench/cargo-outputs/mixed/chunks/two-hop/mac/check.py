"""Pack and verify both archive magics using native binaries."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import struct
import subprocess


def sha(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def command(args):
    return subprocess.check_output(args,timeout=90)


def footer(path):
    blob=path.read_bytes()
    offset,_,magic=struct.unpack("<QQ8s",blob[-24:])
    index=json.loads(blob[offset:-24])
    depths=[]
    for index_id,chunk in enumerate(index["chunks"]):
        donor=chunk.get("b")
        if donor is not None:
            assert donor < index_id
        depths.append(0 if donor is None else depths[donor]+1)
    return magic.decode(),index,depths


def verify(binary,manifest,archive,expected_depth):
    magic,index,depths=footer(archive)
    assert max(depths)==expected_depth
    assert magic==("ANTLAB05" if expected_depth==2 else "ANTLAB03"),magic
    expected=json.loads(Path(manifest).read_text())["groups"][0]["files"]
    official=json.loads(command([binary,"verify",archive,manifest]))
    assert official["files_verified"]==len(expected) and official["reads_verified"]==1024
    direct=0
    crossing=0
    for item in index["items"]:
        rel=item["path"].split("/",1)[1]
        original=(Path("native")/rel).read_bytes()
        whole=command([binary,"read",archive,item["path"],"0",str(len(original))])
        assert hashlib.sha256(whole).hexdigest()==expected[rel]["sha256"] and whole==original
        direct+=1
        if "compat-depth" not in rel:
            continue
        if expected_depth==2:
            recipe=index["recipes"][item["recipe"]]
            assert len(recipe)==3 and [depths[i] for i in recipe]==[0,1,2]
        for boundary in range(4096,len(original),4096):
            offset,length=boundary-27,109
            actual=command([binary,"read",archive,item["path"],str(offset),str(length)])
            assert actual==original[offset:offset+length]
            crossing+=1
    return dict(magic=magic,max_depth=max(depths),depth_two_blocks=depths.count(2),
                file_bytes_verified=direct,cross_boundary_reads=crossing,whole_sha256=sha(archive))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--binary",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--existing",action="store_true")
    a=p.parse_args()
    binary=a.binary.resolve(strict=True)
    result={"platform":platform.system(),"arch":platform.machine(),"source_sha256":sha(Path("src/main.rs")),
            "lock_sha256":sha(Path("Cargo.lock")),"archives":[]}
    for depth,name in [(2,"compat-depth-two"),(1,"compat-depth-one")]:
        manifest=Path(name+".json")
        archive=Path(name+(".foreign.anton" if a.existing else ".anton"))
        if not a.existing:
            packed=json.loads(command([binary,"pack",manifest,archive,"fixed","4096","12","0","true"]))
            assert (packed["second_hop_chunks"]>0)==(depth==2)
        record=verify(binary,manifest,archive,depth)
        assert record["cross_boundary_reads"]==depth
        if not a.existing:
            repeat=subprocess.run([binary,"pack",manifest,archive,"fixed","4096","12","0","true"],
                                  capture_output=True,timeout=10)
            assert repeat.returncode!=0 and b"destination exists" in repeat.stderr
            assert sha(archive)==record["whole_sha256"]
        result["archives"].append(record)
    result["foreign_archive"]=a.existing
    result["no_clobber"]=None if a.existing else True
    result["status"]="COMPLETE"
    a.output.write_text(json.dumps(result,indent=2)+"\n")


if __name__=="__main__":
    main()
