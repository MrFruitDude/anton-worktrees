"""Measure Git's foreground refresh inside packaged T3 RPCs in private APFS profiles."""
import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time

import measured
import checks


def read_spans(events, start_us, end_us):
    sessions = defaultdict(list)
    for event in events:
        sessions[event["sid"]].append(event)
    spans = []
    for session in sessions.values():
        begin = next((e for e in session if e["event"] == "start"), None)
        end = next((e for e in session if e["event"] == "exit"), None)
        if not begin or not end:
            continue
        if "update-index" not in begin["argv"] or "--force-write-index" not in begin["argv"]:
            continue
        def us(event):
            return round(1e6 * datetime.fromisoformat(event["time"].replace("Z", "+00:00")).timestamp())
        if not start_us <= us(begin) <= us(end) <= end_us:
            continue
        copied = any(e.get("param","").lower() == "git_index_file" and e.get("value") for e in session)
        spans.append(dict(ms=(us(end)-us(begin))/1000, alternate_index=copied, exit=end["code"],
                          counters={e["key"]: e.get("value") for e in session
                                    if e.get("key","").startswith("refresh/")}))
    return spans


def main():
    parser = argparse.ArgumentParser()
    for key in ("t3","fixture-repo","writer","output","scratch","node"):
        parser.add_argument("--"+key,type=Path,required=True)
    a = parser.parse_args()
    a.path="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    a.messages,a.mixed,a.skip_browser,a.sample_mtime,a.repeats=80,False,True,False,4
    a.rust=a.writer
    assert measured.sha(a.t3)==checks.SHA256["t3"]
    head=measured.output("git","-C",a.fixture_repo,"rev-parse","HEAD")
    code=Path(measured.__file__).read_text()
    marker='    if a.variant == "writer":'
    assert marker in code
    code=code.replace(marker,'''    if a.trace_enabled:
        (home / ".gitconfig").write_text("[trace2]\\n\\teventTarget = " + str(root / "events.jsonl") + "\\n\\tenvVars = GIT_INDEX_FILE\\n")
'''+marker,1)
    for before,after in [('            start = time.monotonic_ns()', '            wall_start = time.time_ns() // 1000\n            start = time.monotonic_ns()'),
                         ('            finish = time.monotonic_ns()', '            finish = time.monotonic_ns()\n            wall_end = time.time_ns() // 1000'),
                         ('"writer_claim":','"start_us":wall_start,"end_us":wall_end,"writer_claim":')]:
        assert code.count(before)==1,before
        code=code.replace(before,after)
    exec(compile(code, measured.__file__, "exec"), measured.__dict__)
    results=dict(status="RUNNING",fixture_tree=checks.FIXTURE_TREE,t3_sha256=measured.sha(a.t3),worker_sha256=measured.sha(a.writer),profiles=[])
    for block,(trace,order) in enumerate([(True,("builtin","plain","writer")), (False,("writer","plain","builtin")), (True,("writer","plain","builtin"))]):
        for variant in order:
            a.variant,a.trace_enabled=variant,trace
            arm="builtin" if variant=="builtin" else "anton"
            with TemporaryDirectory(dir=a.scratch) as d:
                root=Path(d)
                row=measured.trial(a,root,arm,None)
                checks.validate(row,arm,head)
                assert all(r["writer_claim"] == (variant=="writer" and r["index"]==1) for r in row["creates"])
                checks.check_edit("/opt/homebrew/bin/git",root,a.path)
                events=[json.loads(line) for line in (root/"events.jsonl").read_text().splitlines()] if trace else []
                requests=[]
                for r in row["creates"]:
                    spans=read_spans(events,r["start_us"],r["end_us"])
                    requests.append(dict(index=r["index"], rpc_ms=r["ms"], first_status_ms=r["first_status_ms"],seed_hits=r["seed_hits"],writer_claim=r["writer_claim"],refresh=spans))
                results["profiles"].append(dict(block=block,trace=trace,variant=variant,requests=requests))
                a.output.write_text(json.dumps(results,indent=2)+"\n")
                print(block,variant,round(requests[1]["rpc_ms"]),requests[1]["refresh"],flush=True)
    results["status"]="COMPLETE"
    a.output.write_text(json.dumps(results,indent=2)+"\n")


if __name__=="__main__":
    main()
