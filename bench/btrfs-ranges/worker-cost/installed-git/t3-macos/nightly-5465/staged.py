"""Check a normal git add while packaged T3 is servicing a new worktree."""
import argparse
import json
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import run as checkout


def event_ns(event):
    return int(datetime.fromisoformat(event["time"]).timestamp() * 1e9)


def observations(tmp, tree):
    sessions = {}
    for line in (tmp / "git-trace.jsonl").read_text().splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue  # Another Git process can still be appending its last line.
        session = sessions.setdefault(e["sid"], {})
        if e["event"] == "start":
            session.update(start=event_ns(e), args=e["argv"])
        elif e["event"] == "def_repo":
            session["repo"] = e.get("worktree")
        elif e["event"] == "exit":
            session.update(end=event_ns(e), code=e["code"])
    return [s for s in sessions.values() if s.get("repo") == str(tree)
            and "--force-write-index" in s.get("args", []) and "end" in s]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "rc6", "rc7", "fixture", "scratch", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    for name in ("t3", "rc6", "rc7", "fixture", "scratch"):
        setattr(args, name, getattr(args, name).resolve(strict=True))
    assert not args.output.exists()
    digests = checkout.verify_inputs(args)
    assert args.server_version.endswith(".5465")
    rows = []

    def check(tmp, env, tree, arm, block, i, returned):
        before = time.time_ns()
        name = "staged-while-server-running.txt"
        file = tree / name
        with file.open("xb") as stream:
            stream.write(b"staged file\n")
        checkout.native(env, tree, "add", "--", name)
        staged_at = time.time_ns()
        file.write_bytes(b"working copy\n")
        expected = b"AM " + name.encode() + b"\n"

        def assert_state():
            assert checkout.native(env, tree, "show", ":" + name) == b"staged file\n"
            assert file.read_bytes() == b"working copy\n"
            assert checkout.native(env, tree, "--no-optional-locks", "status", "--porcelain") == expected

        assert_state()
        time.sleep(1.5)
        assert_state()
        refreshes = observations(tmp, tree)
        assert any(s["end"] <= returned and s["code"] == 0 for s in refreshes), refreshes
        delayed = [dict(start_ms=(s["start"]-returned)/1e6, end_ms=(s["end"]-returned)/1e6,
                        exit=s["code"]) for s in refreshes if s["start"] > returned]
        rows.append(dict(arm=arm, block=block, warm=i, edit_started_ms=(before-returned)/1e6,
                         staged_ms=(staged_at-returned)/1e6, later_refreshes=delayed,
                         staged_and_unstaged_verified=True))
        checkout.native(env, tree, "restore", "--staged", "--", name)
        file.unlink()

    root = Path(tempfile.mkdtemp(prefix="staged-", dir=args.scratch))
    rpc = root / "rpc.mjs"
    rpc.write_text(checkout.NODE_RPC)
    for block, order in enumerate((("stock", "builtin", "rc7"), ("rc7", "builtin", "stock")), 1):
        for position, arm in enumerate(order, 1):
            tmp = Path(tempfile.mkdtemp(prefix=arm+"-", dir=root))
            checkout.trial(args, tmp, rpc, arm, block, position, after_first_status=check)
            args.output.write_text(json.dumps(dict(status="RUNNING", sha256=digests, rows=rows), indent=2) + "\n")
            print(block, arm, len(rows), flush=True)
    assert len(rows) == 18
    args.output.write_text(json.dumps(dict(status="COMPLETE", sha256=digests, rows=rows), indent=2) + "\n")


if __name__ == "__main__":
    main()
