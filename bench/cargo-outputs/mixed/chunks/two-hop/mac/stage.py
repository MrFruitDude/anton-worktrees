"""Create a tiny mixed fixture, with a deterministic depth-two chunk witness."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random


def digest(data):
    return hashlib.sha256(data).hexdigest()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--inventory",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    inventory=json.loads(a.inventory.read_text())
    group=a.output/"native"
    group.mkdir(parents=True)
    track={}
    seen=set()
    for pick in (0,1):
        source=inventory["groups"][pick]
        taken=0
        for relative,row in sorted(source["files"].items(),key=lambda pair: pair[1]["bytes"]):
            if not 64 << 10 <= row["bytes"] <= 96 << 10 or row["sha256"] in seen:
                continue
            suffix=Path(relative).suffix
            dest=f"target/debug/deps/libfixture-{len(track):02}{suffix}"
            target=group/dest
            target.parent.mkdir(parents=True,exist_ok=True)
            with os.fdopen(os.open(Path(source["root"])/relative,
                                    os.O_RDONLY | getattr(os, "O_NOATIME", 0) | os.O_NOFOLLOW),"rb") as file:
                data=file.read()
            assert len(data)==row["bytes"] and digest(data)==row["sha256"]
            target.write_bytes(data)
            track[dest]=row
            seen.add(row["sha256"])
            taken+=1
            if taken==3:
                break
        assert taken==3
    rng=random.Random(583)
    chunk=lambda n: bytes(rng.getrandbits(8) for _ in range(n))
    first=chunk(4096)
    middle=first[:2048]+chunk(2048)
    last=chunk(2048)+middle[2048:]
    for label, data in (("compat-depth-two",first+middle+last),("compat-depth-one",first+middle)):
        rel=f"target/debug/deps/lib00-{label}.rmeta"
        path=group/rel
        path.write_bytes(data)
        item={"bytes":len(data),"sha256":digest(data)}
        files=track|{rel:item} if label.endswith("two") else {rel:item}
        (a.output/f"{label}.json").write_text(json.dumps({"groups":[{"root":"native","files":files}]})+"\n")


if __name__=="__main__":
    main()
