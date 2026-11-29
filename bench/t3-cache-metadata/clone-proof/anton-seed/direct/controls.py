"""Exercise the direct monitor client through the sealed-seed compatibility suite."""

import argparse
import json
import sys
import tempfile
from pathlib import Path

from issue import obtain

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run as suite
from bootstrap_index import git, native_token


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("anton", "fixture", "proof", "token", "output"):
        parser.add_argument(
            "--" + name, type=lambda p: Path(p).resolve(), required=True
        )
    parser.add_argument("--branch", default="main")
    args = parser.parse_args()
    observations = []
    fallback = {}

    def query(repo, admin):
        # Exercise fallback separately, before taking the cursor used in the proof.
        if not fallback:
            missing = admin / "nonexistent-monitor-client"
            assert not missing.exists()
            data, evidence = obtain(missing, repo, admin, native_token, git)
            assert evidence["source"] == "git" and data[:4] == b"FSMN"
            fallback.update(evidence)
        extension, timing = obtain(args.token, repo, admin, native_token, git)
        assert timing["source"] == "socket", timing
        observations.append(timing)
        return extension, timing

    suite.native_token = query
    with tempfile.TemporaryDirectory(
        prefix="anton-ipc-controls-", dir="/private/tmp"
    ) as tmp:
        result = suite.run(args, Path(tmp))
    assert len(result["controls"]) == 7 and all(
        r["detected"] for r in result["controls"]
    )
    assert len(observations) == 10 and fallback
    result.update(direct_queries=observations, git_fallback=fallback, status="COMPLETE")
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
