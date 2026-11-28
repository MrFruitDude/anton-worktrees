"""Six counterbalanced matched blocks over an already-open, authenticated WS."""
import itertools
import json
import sys
import tempfile
from pathlib import Path
from statistics import median
from types import SimpleNamespace

from t3_builtin_cache import trial, sha

root, app, candidate, workload = sys.argv[1:]
root, candidate = Path(root).resolve(), Path(candidate).resolve()
bundle = str(root/"source.bundle") if workload=="source" else None
opts = SimpleNamespace(t3=app, rust=candidate, node="/opt/homebrew/bin/node",
    path="/opt/homebrew/bin:/usr/bin:/bin", persistent=True, mixed=False, fixture_repo=bundle)
dest=root/"exact-results"/f"rpc-{workload}.json"
identity={"head":"5111f1b0cf1ce7b6245219dc96e85da793103b50",
    "anton_sha256":sha(candidate),"t3_sha256":sha(app),"client_sha256":sha(Path(__file__).with_name("connection.mjs")),
    "workload":workload,"transport":"one persistent WebSocket per disposable profile"}
result=json.loads(dest.read_text()) if dest.exists() else dict(**identity,samples=[])
assert all(result[k]==v for k,v in identity.items())
for block, arms in enumerate(itertools.permutations(("stock","builtin","anton")),1):
    for position,arm in enumerate(arms,1):
        if any(row["block"]==block and row["arm"]==arm for row in result["samples"]):continue
        with tempfile.TemporaryDirectory(dir=root,ignore_cleanup_errors=True) as temp:
            row=trial(opts,Path(temp),arm,None)
        creates=row["creates"]
        assert len({r["rpc_timing"]["connection_pid"] for r in creates})==1
        row.update(block=block,position=position)
        result["samples"].append(row)
        atomic=dest.with_suffix(".tmp")
        atomic.write_text(json.dumps(result,indent=2)+"\n")
        atomic.replace(dest)
        print(workload,block,arm,round(median(r["rpc_timing"]["request_reply_ms"] for r in creates[1:]),1),flush=True)
