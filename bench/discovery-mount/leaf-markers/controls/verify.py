#!/usr/bin/env python3
"""Qualify discovery through public watch/maintain commands on home Btrfs."""
import argparse
import collections
import hashlib
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import tempfile
import time

DATA_SIZE = 65536
EMPTY_LEAVES = 300
PROBE_LIMIT = 8


class Fixture:
    def __init__(self, home, binary):
        self.home = home
        self.binary = binary.resolve(strict=True)
        with self.binary.open("rb") as file:
            self.digest = hashlib.file_digest(file, "sha256").hexdigest()
        self.state = home / "state"
        self.roots = [home / "watch-a", home / "watch-b"]
        self.watched = set()
        self.expected = {}
        self.exclusions = set()
        self.clean = {}
        self.cases = {}
        self.restricted = {}
        self.rng = random.Random(221)
        self.log = home / "git-probes"
        self.env = {
            "HOME": str(home), "STRATA_HOME": str(self.state),
            "PATH": f"{home / 'bin'}:/usr/bin:/bin", "LC_ALL": "C",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_OPTIONAL_LOCKS": "0", "FIXTURE_PROBES": str(self.log),
        }
        (home / "bin").mkdir(parents=True)
        wrapper = home / "bin/git"
        wrapper.write_text("""#!/bin/sh
if [ "$*" = 'rev-parse --path-format=absolute --show-toplevel --git-dir --git-common-dir' ]; then
    probe=$(pwd -P)
    printf '%s\\n' "$probe" >> "$FIXTURE_PROBES"
    if [ "$probe" = "${FIXTURE_PAUSE_AT:-}" ]; then
        : > "$FIXTURE_PAUSED"
        exec /usr/bin/sleep 30
    fi
fi
exec /usr/bin/git "$@"
""")
        wrapper.chmod(0o700)
        self.log.touch()
        for root in self.roots:
            (root / "group").mkdir(parents=True)

    def run(self, *args, cwd=None):
        result = subprocess.run(args, cwd=cwd, env=self.env, capture_output=True, timeout=20)
        assert result.returncode == 0 and not result.stderr, (
            args, result.returncode, result.stdout, result.stderr
        )
        return result.stdout

    def git(self, cwd, *args):
        return self.run("/usr/bin/git", "-c", "user.name=Fixture",
                        "-c", "user.email=fixture@example.invalid", *args, cwd=cwd)

    def relative(self, path):
        return str(path.relative_to(self.home))

    def watch(self, root):
        assert self.run(self.binary, "watch", root) == b""
        self.watched.add(root)

    def make_repo(self, repo):
        self.git(repo.parent, "init", "-qb", "main", repo)
        data = self.rng.randbytes(DATA_SIZE)
        (repo / "data").write_bytes(data)
        self.git(repo, "add", "data")
        self.git(repo, "commit", "-qm", "Fixture")
        self.clean[repo] = (data, self.git(repo, "rev-parse", "HEAD"))

    def add_link(self, name, repo, linked, expected=False):
        self.git(repo, "worktree", "add", "-q", "--detach", linked)
        assert (linked / ".git").read_bytes().startswith(b"gitdir: ")
        self.clean[linked] = self.clean[repo]
        self.cases[name] = self.relative(linked)
        if expected:
            self.expected[self.relative(repo / ".git")] = self.relative(repo)

    def link_case(self, name, repo, linked, expected=False):
        self.make_repo(repo)
        self.add_link(name, repo, linked, expected)

    def setup(self):
        first, second = self.roots
        for index in range(12):
            root = self.roots[index % 2]
            name = f"positive-{index:02}"
            self.link_case(name, root / f"source-{name}", root / "group" / name, True)
        self.link_case("cross-root", second / "source-cross-root", first / "group/cross-root", True)
        self.link_case("outside-common", self.home / "source-outside", second / "group/outside")
        for name, relative in (
            ("hidden", ".hidden"), ("skipped", "node_modules"),
            ("opaque", os.fsdecode(b"opaque-\xff")), ("depth-three", "third-level/child"),
            ("group-writable", "writable"), ("search-denied", "unsearchable"),
            ("symlink-directory", ".symlink-target"),
        ):
            linked = first / "group" / relative
            self.link_case(name, first / f"source-{name}", linked)
            if name in {"group-writable", "search-denied"}:
                self.restricted[linked] = 0o770 if name == "group-writable" else 0o400
            if name == "symlink-directory":
                (linked.parent / "directory-link").symlink_to(linked, target_is_directory=True)

        for name in ("regular-marker", "dangling-marker", "directory-marker", "fifo-marker"):
            leaf = second / "group" / name
            leaf.mkdir()
            marker = leaf / ".git"
            if name == "regular-marker":
                marker.write_text("unrelated content\n")
            elif name == "dangling-marker":
                marker.symlink_to("missing-target")
            elif name == "directory-marker":
                marker.mkdir()
            else:
                os.mkfifo(marker, 0o600)
            self.cases[name] = self.relative(leaf)

        for root in self.roots:
            for index in range(EMPTY_LEAVES):
                (root / "group" / f"empty-{index:04}-pagination-entry").mkdir()
            self.watch(root)
        self.late_repo = second / "source-late"
        self.make_repo(self.late_repo)
        self.late_link = second / "group/late"
        self.late_link.mkdir()
        for path, mode in self.restricted.items():
            path.chmod(mode)

    def registry(self):
        status = json.loads(self.run(self.binary, "status"))
        assert status["trusted_roots"] == [str(root) for root in self.roots if root in self.watched]
        assert status["state"] == str(self.state)
        assert {self.relative(Path(path)) for path in status["excluded"]} == self.exclusions
        return {self.relative(Path(key)): self.relative(Path(value))
                for key, value in status["registered"].items()}

    def maintain(self):
        before = self.registry()
        offset = self.log.stat().st_size
        start = time.monotonic()
        reports = [json.loads(line) for line in self.run(self.binary, "maintain").splitlines()]
        elapsed = round((time.monotonic() - start) * 1000, 3)
        after = self.registry()
        assert before.items() <= after.items() <= self.expected.items(), after
        assert len(reports) == len(after), reports
        for report in reports:
            assert report["status"] in {"complete", "idle"}, report
            assert not report["limited"] and report["worktrees"] == 2, report
        with self.log.open("rb") as log:
            log.seek(offset)
            probes = [self.relative(Path(os.fsdecode(line))) for line in log.read().splitlines()]
        assert len(probes) <= PROBE_LIMIT, probes
        cursor = json.loads((self.state / "discovery.json").read_text())
        assert cursor["depth"] == 2 and set(cursor["scans"]) == set(map(str, self.watched)), cursor
        scans = {self.relative(Path(path)): state for path, state in cursor["scans"].items()}
        return {"enrolled": sorted(set(after) - set(before)), "candidate_git_calls": probes,
                "reports": reports, "elapsed_ms": elapsed, "scans": scans}

    def settle(self, count):
        rows = []
        for _ in range(40):
            rows.append(self.maintain())
            if all(not scan.get("stack") and scan.get("rescan_at", 0) > time.time()
                   for scan in rows[-1]["scans"].values()):
                break
        else:
            raise AssertionError(("scan never settled", rows))
        assert self.registry() == self.expected, (self.registry(), self.expected)
        accepted = sum(report["bytes_accepted"] for row in rows for report in row["reports"])
        assert accepted == count * DATA_SIZE, (accepted, count, rows)
        return rows, {"passes": len(rows), "enrolled": count, "bytes_accepted": accepted}

    def initial(self):
        assert not self.registry()
        rows, summary = self.settle(13)
        assert len(rows) > 1 and any(scan.get("stack") for scan in rows[0]["scans"].values())
        probes = [probe for row in rows for probe in row["candidate_git_calls"]]
        expected = [self.cases[f"positive-{index:02}"] for index in range(12)]
        expected.append(self.cases["cross-root"])
        assert collections.Counter(probes) == collections.Counter(expected), probes
        assert max(len(row["candidate_git_calls"]) for row in rows) == PROBE_LIMIT, rows
        return {"passes": rows, "summary": summary}

    def prepare_late(self, initial):
        previous = initial["passes"][-1]["scans"]
        self.add_link("late", self.late_repo, self.late_link)
        quiet = self.maintain()
        assert not quiet["enrolled"] and not quiet["candidate_git_calls"], quiet
        assert quiet["scans"] == previous, quiet
        return max(scan["rescan_at"] for scan in previous.values()), quiet

    def rescan(self):
        self.expected[self.relative(self.late_repo / ".git")] = self.relative(self.late_repo)
        rows, summary = self.settle(1)
        probes = [probe for row in rows for probe in row["candidate_git_calls"]]
        assert probes == [self.cases["late"]], probes
        return {"passes": rows, "summary": summary}

    def restore(self):
        for path in self.restricted:
            path.chmod(0o700)

    def verify(self):
        self.restore()
        for repo, (data, head) in self.clean.items():
            assert not self.git(repo, "status", "--porcelain=v1", "-z"), repo
            assert self.git(repo, "rev-parse", "HEAD") == head, repo
            assert (repo / "data").read_bytes() == data, repo
        return {"binary_sha256": self.digest, "cases": self.cases,
                "registered": self.registry(), "git_clean_count": len(self.clean)}


def interrupt_probe(fixture, linked):
    paused = fixture.home / "probe-paused"
    env = fixture.env | {"FIXTURE_PAUSE_AT": str(linked), "FIXTURE_PAUSED": str(paused)}
    process = subprocess.Popen(
        [fixture.binary, "maintain"], env=env, start_new_session=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 10
        while not paused.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.001)
        assert paused.exists() and process.poll() is None, "maintenance never paused in Git"
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        stdout, stderr = process.communicate(timeout=5)
    assert process.returncode == -signal.SIGKILL and not stdout and not stderr


def recovery(fixture, case):
    first, second = fixture.roots
    fixture.watch(first)
    existing = first / "source-existing"
    fixture.link_case("existing", existing, first / "group/existing", True)
    excluded = first / "source-excluded"
    fixture.link_case("excluded", excluded, first / "group/excluded")
    assert fixture.run(fixture.binary, "unregister", excluded) == b""
    fixture.exclusions.add(fixture.relative(excluded / ".git"))
    initial, _ = fixture.settle(1)
    assert [probe for row in initial for probe in row["candidate_git_calls"]] == [
        fixture.cases["existing"]
    ]
    cursor = fixture.state / "discovery.json"
    saved = cursor.read_bytes()
    if case == "missing":
        cursor.unlink()
    elif case == "malformed":
        cursor.write_bytes(b'{"depth": false, "scans": <bad>}\n')
    elif case == "truncated":
        cursor.write_bytes(saved[: len(saved) // 2])
    else:
        assert case == "sigkill"
        fixture.watch(second)

    linked = (second if case == "sigkill" else first) / "group/future"
    future = first / "source-future"
    fixture.link_case("future", future, linked)
    observed_signal = None
    if case == "sigkill":
        interrupt_probe(fixture, linked)
        assert cursor.read_bytes() == saved
        assert fixture.registry() == fixture.expected
        probes = fixture.log.read_text().splitlines()
        assert probes[-1] == str(linked), probes
        observed_signal = "SIGKILL"
    fixture.expected[fixture.relative(future / ".git")] = fixture.relative(future)
    passes, summary = fixture.settle(1)
    assert [probe for row in passes for probe in row["candidate_git_calls"]] == [
        fixture.cases["future"]
    ]
    return fixture.verify() | {
        "signal_at_git_probe": observed_signal,
        "excluded": sorted(fixture.exclusions),
        "passes": [reduce_pass(row) for row in passes],
        "summary": summary,
    }


def reduce_pass(row):
    reports = row["reports"]
    return {
        "enrolled": row["enrolled"],
        "candidate_git_calls": row["candidate_git_calls"],
        "elapsed_ms": row["elapsed_ms"],
        "directory_stack_depths": {
            root: len(scan.get("stack", [])) for root, scan in row["scans"].items()
        },
        "reports": len(reports),
        "report_statuses": dict(collections.Counter(report["status"] for report in reports)),
        "bytes_accepted": sum(report["bytes_accepted"] for report in reports),
    }


def reduce_results(results):
    for arm in results.values():
        for phase in ("initial", "rescan"):
            arm[phase]["passes"] = [reduce_pass(row) for row in arm[phase]["passes"]]
        arm["before_rescan"] = reduce_pass(arm["before_rescan"])
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--fixture-parent", type=Path, default=Path.home())
    parser.add_argument("--recovery-only", action="store_true")
    args = parser.parse_args()
    assert os.geteuid() != 0, "search-denied control requires a non-root user"
    parent = args.fixture_parent.resolve(strict=True)
    mount = subprocess.check_output(
        ["findmnt", "-n", "-o", "TARGET,SOURCE,FSTYPE,OPTIONS", "-T", parent], text=True
    ).strip().split()
    assert mount[2] == "btrfs", mount
    with tempfile.TemporaryDirectory(prefix="anton-discovery-leaf-controls-", dir=parent) as tmp:
        fixtures = {name: Fixture(Path(tmp) / name, getattr(args, name))
                    for name in ("baseline", "candidate")}
        assert fixtures["baseline"].digest != fixtures["candidate"].digest, "binaries are identical"
        results = {}
        due_times = []
        recovery_runs = {}
        for name in fixtures:
            recovery_runs[name] = {
                case: recovery(Fixture(Path(tmp) / f"{name}-{case}", getattr(args, name)), case)
                for case in ("missing", "malformed", "truncated", "sigkill")
            }
        try:
            if not args.recovery_only:
                for fixture in fixtures.values():
                    fixture.setup()
                for name, fixture in fixtures.items():
                    initial = fixture.initial()
                    due, quiet = fixture.prepare_late(initial)
                    due_times.append(due)
                    results[name] = {"initial": initial, "before_rescan": quiet}
                time.sleep(max(0, max(due_times) + 0.05 - time.time()))
                for name, fixture in fixtures.items():
                    results[name]["rescan"] = fixture.rescan()
                    results[name].update(fixture.verify())
        finally:
            for fixture in fixtures.values():
                fixture.restore()
    if results:
        for key in ("registered", "git_clean_count", "cases"):
            assert results["baseline"][key] == results["candidate"][key], key
    for case in recovery_runs["baseline"]:
        for key in ("registered", "excluded", "git_clean_count", "cases", "signal_at_git_probe"):
            assert recovery_runs["baseline"][case][key] == recovery_runs["candidate"][case][key]
    print(json.dumps({"result": "PASS", "filesystem": mount[2],
                      "empty_leaves_per_root": EMPTY_LEAVES,
                      "positive_probe_limit": PROBE_LIMIT, "arms": reduce_results(results),
                      "recovery": recovery_runs},
                     indent=2))


if __name__ == "__main__":
    main()
