#!/usr/bin/env python3
"""Scratch model: share immutable eligible Git index manifests across roots."""

from __future__ import annotations
import argparse, hashlib, json, os, random, shutil, sqlite3, subprocess, tempfile, time, resource, stat
from pathlib import Path
from compression import zstd

V4_SCHEMA = """
CREATE TABLE roots(root BLOB PRIMARY KEY, signature TEXT NOT NULL);
CREATE TABLE files(id INTEGER PRIMARY KEY AUTOINCREMENT, root BLOB NOT NULL REFERENCES roots(root) ON DELETE CASCADE, path BLOB NOT NULL, mode BLOB NOT NULL, blob BLOB NOT NULL, pending INTEGER NOT NULL DEFAULT 1, donor INTEGER, offset INTEGER NOT NULL DEFAULT 0, stamp TEXT, UNIQUE(root,path));
CREATE INDEX pending_files ON files(id) WHERE pending=1;
CREATE INDEX donors ON files(path,mode,blob,id);
CREATE TABLE last_refresh(time REAL NOT NULL);
CREATE TABLE path_names(id INTEGER PRIMARY KEY AUTOINCREMENT, name BLOB NOT NULL UNIQUE);
"""
NORM_SCHEMA = """
CREATE TABLE roots(root BLOB PRIMARY KEY, signature TEXT NOT NULL, manifest INTEGER NOT NULL, root_order INTEGER NOT NULL);
CREATE INDEX roots_manifest ON roots(manifest,root_order);
CREATE TABLE manifests(id INTEGER PRIMARY KEY AUTOINCREMENT, fingerprint BLOB NOT NULL);
CREATE INDEX manifest_fingerprints ON manifests(fingerprint);
CREATE TABLE manifest_entries(manifest INTEGER NOT NULL, position INTEGER NOT NULL, path INTEGER NOT NULL, mode BLOB NOT NULL, blob BLOB NOT NULL, PRIMARY KEY(manifest,position));
CREATE INDEX manifest_donors ON manifest_entries(path,mode,blob,manifest,position);
CREATE TABLE path_names(id INTEGER PRIMARY KEY AUTOINCREMENT, name BLOB NOT NULL UNIQUE);
CREATE TABLE queue_state(root BLOB PRIMARY KEY, cursor INTEGER NOT NULL, offset INTEGER NOT NULL DEFAULT 0, stamp TEXT);
CREATE TABLE last_refresh(time REAL NOT NULL);
"""
PACKED_SCHEMA = """
CREATE TABLE roots(root BLOB PRIMARY KEY, signature TEXT NOT NULL, manifest INTEGER NOT NULL, root_order INTEGER NOT NULL);
CREATE INDEX roots_manifest ON roots(manifest,root_order);
CREATE TABLE manifests(id INTEGER PRIMARY KEY AUTOINCREMENT, fingerprint BLOB NOT NULL, record_count INTEGER NOT NULL, payload BLOB NOT NULL);
CREATE INDEX manifest_fingerprints ON manifests(fingerprint);
CREATE TABLE queue_state(root BLOB PRIMARY KEY, cursor INTEGER NOT NULL, offset INTEGER NOT NULL DEFAULT 0, stamp TEXT);
CREATE TABLE last_refresh(time REAL NOT NULL);
"""


def call(argv, env, *, cwd=None, input=None):
    p = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        input=input,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if p.returncode:
        raise RuntimeError(
            f"{argv}: {p.returncode}: {p.stderr.decode(errors='replace')[:500]}"
        )
    return p.stdout


def git(repo, *args, env, input=None):
    return call(["git", "-C", str(repo), *args], env, input=input)


def make_fixture(repo, revision, cone, count, root):
    home = root / "home"
    home.mkdir()
    env = {
        **os.environ,
        "HOME": str(home),
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }
    src = root / "source"
    call(["git", "clone", "--shared", "--no-checkout", str(repo), str(src)], env)
    git(src, "config", "extensions.worktreeConfig", "true", env=env)
    roots = [src]
    for i in range(count):
        dest = root / f"linked-{i:02d}"
        git(
            src,
            "worktree",
            "add",
            "--detach",
            "--no-checkout",
            str(dest),
            revision,
            env=env,
        )
        git(dest, "sparse-checkout", "init", "--cone", "--sparse-index", env=env)
        git(dest, "sparse-checkout", "set", *cone.split(","), env=env)
        git(dest, "checkout", "--detach", revision, env=env)
        roots.append(dest)
    git(src, "sparse-checkout", "init", "--cone", "--sparse-index", env=env)
    git(src, "sparse-checkout", "set", *cone.split(","), env=env)
    git(src, "checkout", "--detach", revision, env=env)
    return src, roots, env


def parse_records(repo, env):
    raw = git(repo, "ls-files", "-t", "--stage", "--sparse", "-z", env=env)
    entries = []
    skipped = {
        "sparse_or_non_H": 0,
        "unsupported_mode": 0,
        "nonzero_stage": 0,
        "unsafe_path": 0,
        "malformed": 0,
    }
    for row in raw.split(b"\0"):
        if not row:
            continue
        if len(row) < 3 or row[1:2] != b" ":
            skipped["malformed"] += 1
            continue
        try:
            meta, name = row[2:].split(b"\t", 1)
            mode, oid, stage = meta.split()
        except ValueError:
            skipped["malformed"] += 1
            continue
        if stage != b"0":
            skipped["nonzero_stage"] += 1
            continue
        if row[:1] != b"H":
            skipped["sparse_or_non_H"] += 1
            continue
        if mode not in (b"100644", b"100755"):
            skipped["unsupported_mode"] += 1
            continue
        if any(part in (b"", b".", b"..", b".git") for part in name.split(b"/")):
            skipped["unsafe_path"] += 1
            continue
        try:
            obj = bytes.fromhex(oid.decode("ascii"))
        except (ValueError, UnicodeDecodeError):
            skipped["malformed"] += 1
            continue
        entries.append((name, mode, obj))
    return entries, skipped


def manifest_key(entries):
    h = hashlib.sha256()
    for name, mode, obj in entries:
        for piece in (name, mode, obj):
            h.update(len(piece).to_bytes(4, "big"))
            h.update(piece)
    return h.digest()


def manifest_groups(manifests, hasher=manifest_key):
    buckets = {}
    assigned = []
    unique = []
    for entries in manifests:
        fp = hasher(entries)
        match = None
        for mid, candidate in buckets.get(fp, []):
            if entries == candidate:
                match = mid
                break
        if match is None:
            match = len(unique)
            unique.append(entries)
            buckets.setdefault(fp, []).append((match, entries))
        assigned.append(match)
    return unique, assigned


def diverge(roots, env):
    # Roots 1-2 and 3-4 use distinct sparse cones.
    for i in (1, 2):
        git(roots[i], "sparse-checkout", "set", "packages/client-runtime", env=env)
    for i in (3, 4):
        git(roots[i], "sparse-checkout", "set", "packages/shared", env=env)
    # Root 5 and 9 stage identical bytes/mode/OID changes, giving equal alternate manifests.
    base_entries, _ = parse_records(roots[5], env)
    path, mode, _ = next(
        x for x in base_entries if x[0].startswith(b"packages/shared/")
    )
    for i in (5, 9):
        p = roots[i] / os.fsdecode(path)
        p.write_bytes(p.read_bytes() + b"\nmanifest-stage-probe\n")
        git(roots[i], "add", "--", os.fsdecode(path), env=env)
    # Intent-to-add control: record Git's actual output, do not assume its OID encoding.
    for i in (6, 10):
        p = roots[i] / "packages/shared/manifest-intent-control.txt"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("intent-to-add content\n")
        git(
            roots[i],
            "add",
            "-N",
            "--",
            "packages/shared/manifest-intent-control.txt",
            env=env,
        )
    # Unmerged control: remove a stage-0 entry and install stages 1/2/3.
    path2, mode2, oid2 = next(
        x for x in base_entries if x[0].startswith(b"packages/shared/") and x[0] != path
    )
    safe = os.fsdecode(path2)
    git(roots[7], "update-index", "--force-remove", "--", safe, env=env)
    payload = b"".join(
        mode2
        + b" "
        + oid2.hex().encode()
        + b" "
        + str(stage).encode()
        + b"\t"
        + path2
        + b"\n"
        for stage in (1, 2, 3)
    )
    call(
        ["git", "-C", str(roots[7]), "update-index", "--index-info"], env, input=payload
    )
    # Executable-bit staging produces a distinct mode manifest.
    path3, _, _ = next(
        x
        for x in base_entries
        if x[0].startswith(b"packages/shared/") and x[0] not in (path, path2)
    )
    p3 = roots[8] / os.fsdecode(path3)
    p3.chmod(p3.stat().st_mode | 0o111)
    git(roots[8], "add", "--", os.fsdecode(path3), env=env)
    odd = "packages/shared/name\nwith\ttab.bin"
    for i in (11, 12):
        p = roots[i] / odd
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"pathname framing control\n")
        git(roots[i], "add", "--", odd, env=env)
    return {
        "intent_path": b"packages/shared/manifest-intent-control.txt",
        "unmerged_path": path2,
    }


def root_key(i):
    return b"" if i == 0 else f"worktrees/linked-{i - 1:02d}".encode()


def path_bytes_index(entries):
    # Assign path_names IDs in first-seen order, matching V4/V5 interning.
    names = {}
    for e in entries:
        if e[0] not in names:
            names[e[0]] = len(names) + 1
    return names


def sqlite_metrics(dbpath):
    c = sqlite3.connect(dbpath)
    pages = c.execute("pragma page_count").fetchone()[0]
    page_size = c.execute("pragma page_size").fetchone()[0]
    objects = []
    for typ, name, sql in c.execute(
        "select type,name,sql from sqlite_master where type in ('table','index') order by type,name"
    ):
        objects.append({"type": typ, "name": name, "sql": sql})
    c.close()
    st = os.stat(dbpath)
    return {
        "bytes": st.st_size,
        "allocated_bytes": st.st_blocks * 512,
        "page_count": pages,
        "page_size": page_size,
        "schema_objects": len(objects),
        "table_count": sum(o["type"] == "table" for o in objects),
        "index_count": sum(o["type"] == "index" for o in objects),
        "objects": objects,
    }


def create_baseline(path, manifests, roots, version):
    names = path_bytes_index([e for m in manifests for e in m])
    c = sqlite3.connect(path)
    c.executescript(V4_SCHEMA)
    c.execute("begin")
    for i, root in enumerate(roots):
        c.execute(
            "insert into roots values(?,?)",
            (root_key(i), hashlib.sha256(root_key(i)).hexdigest()),
        )
    c.executemany(
        "insert into path_names(id,name) values(?,?)",
        [(v, k) for k, v in names.items()],
    )
    seen = set()
    ordered = []
    for i, (root, entries) in enumerate(zip(roots, manifests)):
        for name, mode, obj in entries:
            key = (names[name], mode, obj if version == 5 else obj.hex().encode())
            pending = 0
            ordered.append((root_key(i), key[0], mode, key[2], pending))
    c.executemany(
        "insert into files(root,path,mode,blob,pending) values(?,?,?,?,?)", ordered
    )
    c.execute("insert into last_refresh values(0)")
    c.execute(f"pragma user_version={version}")
    c.commit()
    c.close()


def create_normalized(path, manifests, roots, grouped):
    unique, assignment = grouped
    names = path_bytes_index([e for m in unique for e in m])
    c = sqlite3.connect(path)
    c.executescript(NORM_SCHEMA)
    c.execute("begin")
    c.executemany(
        "insert into path_names(id,name) values(?,?)",
        [(v, k) for k, v in names.items()],
    )
    c.executemany(
        "insert into manifests(id,fingerprint) values(?,?)",
        [(i + 1, manifest_key(entries)) for i, entries in enumerate(unique)],
    )
    for i, entries in enumerate(unique):
        c.executemany(
            "insert into manifest_entries values(?,?,?,?,?)",
            [(i + 1, pos, names[n], m, o) for pos, (n, m, o) in enumerate(entries)],
        )
    states = []
    for i, (root, entries, mid) in enumerate(zip(roots, manifests, assignment)):
        c.execute(
            "insert into roots values(?,?,?,?)",
            (root_key(i), hashlib.sha256(root_key(i)).hexdigest(), mid + 1, i),
        )
        states.append((root_key(i), len(entries), 0, None))
    c.executemany(
        "insert into queue_state(root,cursor,offset,stamp) values(?,?,?,?)", states
    )
    c.execute("insert into last_refresh values(0)")
    c.execute("pragma user_version=1")
    c.commit()
    c.close()
    return unique, assignment


def encode_manifest(entries):
    out = bytearray()
    for name, mode, obj in entries:
        out.extend(len(name).to_bytes(4, "little"))
        out.extend(name)
        out.append(1 if mode == b"100644" else 2)
        if len(obj) not in (20, 32):
            raise ValueError("unexpected Git object ID width")
        out.append(len(obj))
        out.extend(obj)
    return bytes(out)


def decode_manifest(payload, count):
    rows = []
    i = 0
    for _ in range(count):
        if i + 4 > len(payload):
            raise ValueError("truncated manifest length")
        size = int.from_bytes(payload[i : i + 4], "little")
        i += 4
        if i + size + 2 > len(payload):
            raise ValueError("truncated manifest record")
        name = payload[i : i + size]
        i += size
        mode_code = payload[i]
        oid_size = payload[i + 1]
        i += 2
        if (
            mode_code not in (1, 2)
            or oid_size not in (20, 32)
            or i + oid_size > len(payload)
        ):
            raise ValueError("invalid manifest record")
        mode = b"100644" if mode_code == 1 else b"100755"
        oid = payload[i : i + oid_size]
        i += oid_size
        rows.append((name, mode, oid))
    if i != len(payload):
        raise ValueError("trailing bytes in manifest")
    return rows


def create_packed(path, manifests, roots, grouped, encoding):
    unique, assignment = grouped
    c = sqlite3.connect(path)
    c.executescript(PACKED_SCHEMA)
    c.execute("begin")
    dictionary = None
    for mid, entries in enumerate(unique, 1):
        raw = encode_manifest(entries)
        payload = (
            raw
            if encoding == "packed"
            else zstd.compress(raw, level=3, zstd_dict=dictionary)
        )
        c.execute(
            "insert into manifests(id,fingerprint,record_count,payload) values(?,?,?,?)",
            (mid, manifest_key(entries), len(entries), payload),
        )
        if mid == 1 and encoding == "dictionary":
            dictionary = zstd.ZstdDict(raw, is_raw=True)
    states = []
    for i, (entries, mid) in enumerate(zip(manifests, assignment)):
        c.execute(
            "insert into roots values(?,?,?,?)",
            (root_key(i), hashlib.sha256(root_key(i)).hexdigest(), mid + 1, i),
        )
        states.append((root_key(i), len(entries), 0, None))
    c.executemany(
        "insert into queue_state(root,cursor,offset,stamp) values(?,?,?,?)", states
    )
    c.execute("insert into last_refresh values(0)")
    c.commit()
    c.close()


def materialize_packed(path, encoding):
    c = sqlite3.connect(path)
    payloads = {
        mid: (count, payload, fingerprint)
        for mid, count, payload, fingerprint in c.execute(
            "select id,record_count,payload,fingerprint from manifests order by id"
        )
    }
    roots = c.execute(
        "select root,manifest,root_order from roots order by root_order"
    ).fetchall()
    c.close()
    decoded = {}
    dictionary = None
    for mid, (count, payload, fingerprint) in payloads.items():
        raw = (
            payload
            if encoding == "packed"
            else zstd.decompress(payload, zstd_dict=dictionary)
        )
        decoded[mid] = decode_manifest(raw, count)
        if manifest_key(decoded[mid]) != fingerprint:
            raise ValueError("stored manifest differs from its fingerprint")
        if mid == 1 and encoding == "dictionary":
            dictionary = zstd.ZstdDict(raw, is_raw=True)
    out = []
    rowid = 1
    for root, mid, _ in roots:
        for name, mode, oid in decoded[mid]:
            out.append((rowid, root, name, mode, oid.hex().encode(), 0, None, 0, None))
            rowid += 1
    return out


def expand_normalized(path):
    c = sqlite3.connect(path)
    out = c.execute("""select row_number() over (order by r.root_order,e.position),r.root,n.name,e.mode,e.blob,0,null,0,null
      from roots r join manifest_entries e on e.manifest=r.manifest
      join queue_state s on s.root=r.root
      join path_names n on n.id=e.path order by r.root_order,e.position""").fetchall()
    c.close()
    return out


def canonical_baseline(path, version):
    c = sqlite3.connect(path)
    names = dict(c.execute("select id,name from path_names"))
    rows = c.execute(
        "select id,root,path,mode,blob,pending,donor,offset,stamp from files order by id"
    ).fetchall()
    c.close()
    return [
        (
            i,
            root,
            names[p],
            m,
            b.hex().encode() if version == 5 else b,
            pending,
            donor,
            offset,
            stamp,
        )
        for i, root, p, m, b, pending, donor, offset, stamp in rows
    ]


def run_case(repo, revision, cone, count, case_name, workdir):
    fx = Path(tempfile.mkdtemp(prefix=f"manifest-{case_name}-", dir=workdir))
    started = time.perf_counter()
    src, roots, env = make_fixture(repo, revision, cone, count, fx)
    controls = diverge(roots, env) if case_name == "diverging" else {}
    capture_cpu = time.process_time()
    capture_children = resource.getrusage(resource.RUSAGE_CHILDREN)
    manifests = []
    skips = []
    for r in roots:
        items, skip = parse_records(r, env)
        manifests.append(items)
        skips.append(skip)
    capture_cpu = time.process_time() - capture_cpu
    capture_child = resource.getrusage(resource.RUSAGE_CHILDREN)
    capture_child_cpu = (capture_child.ru_utime + capture_child.ru_stime) - (
        capture_children.ru_utime + capture_children.ru_stime
    )
    group_wall = time.perf_counter()
    group_cpu = time.process_time()
    unique, assignment = manifest_groups(manifests)
    group_wall = time.perf_counter() - group_wall
    group_cpu = time.process_time() - group_cpu
    logical = allocated = files_seen = 0
    for root, entries in zip(roots, manifests):
        for name, _, _ in entries:
            try:
                st = (root / os.fsdecode(name)).lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(st.st_mode):
                files_seen += 1
                logical += st.st_size
                allocated += st.st_blocks * 512
    collision_groups, collision_assign = manifest_groups(
        [[(b"path", b"100644", b"\x00" * 20)], [(b"path", b"100644", b"\x01" * 20)]],
        hasher=lambda _: b"forced-collision",
    )
    if len(collision_groups) != 2 or collision_assign != [0, 1]:
        raise RuntimeError("forced hash collision merged unequal manifests")
    out = {
        "forced_hash_collision_kept_distinct": len(collision_groups) == 2,
        "case": case_name,
        "roots": len(roots),
        "records_total": sum(map(len, manifests)),
        "unique_manifests": len(unique),
        "manifest_assignments": assignment,
        "manifest_sizes": [len(x) for x in unique],
        "skipped_by_root": skips,
        "indexed_worktree_file_data": {
            "regular_files_seen": files_seen,
            "logical_bytes": logical,
            "allocated_bytes": allocated,
        },
        "fixture_setup_and_capture_wall_s": time.perf_counter() - started,
        "index_capture_process_cpu_s": capture_cpu,
        "git_index_capture_child_cpu_s": capture_child_cpu,
        "exact_manifest_grouping_wall_s": group_wall,
        "exact_manifest_grouping_process_cpu_s": group_cpu,
    }
    build_metrics = {}
    candidate_orders = ["normalized", "packed", "zstd", "dictionary"]
    random.Random(701).shuffle(candidate_orders)
    orders = ["v4", "v5"] + candidate_orders
    for arm in orders:
        path = fx / f"{case_name}-{arm}.sqlite"
        before = time.process_time()
        t = time.perf_counter()
        if arm == "v4":
            create_baseline(path, manifests, roots, 4)
        elif arm == "v5":
            create_baseline(path, manifests, roots, 5)
        elif arm == "normalized":
            create_normalized(path, manifests, roots, (unique, assignment))
        else:
            create_packed(path, manifests, roots, (unique, assignment), arm)
        build_wall = time.perf_counter() - t
        build_cpu = time.process_time() - before
        m = sqlite_metrics(path)
        material_wall = material_cpu = None
        expanded_equal = None
        expanded_hash = None
        if arm in candidate_orders:
            ref = canonical_baseline(fx / f"{case_name}-v5.sqlite", 5)
            before = time.process_time()
            t = time.perf_counter()
            if arm != "normalized":
                expanded = materialize_packed(path, arm)
            else:
                expanded = [
                    (
                        i,
                        root,
                        name,
                        mode,
                        blob.hex().encode(),
                        pending,
                        donor,
                        offset,
                        stamp,
                    )
                    for i, root, name, mode, blob, pending, donor, offset, stamp in expand_normalized(
                        path
                    )
                ]
            material_wall = time.perf_counter() - t
            material_cpu = time.process_time() - before
            expanded_equal = expanded == ref
            expanded_hash = hashlib.sha256(repr(expanded).encode()).hexdigest()
            key = lambda row: (row[2], row[3], row[4])
            donor_order = {}
            expanded_donor_order = {}
            for row in ref:
                donor_order.setdefault(key(row), []).append(row[0])
            for row in expanded:
                expanded_donor_order.setdefault(key(row), []).append(row[0])
            donor_order_equal = donor_order == expanded_donor_order
            if not expanded_equal or not donor_order_equal:
                raise RuntimeError(f"{arm} expansion differs from V5 for {case_name}")
        build_metrics[arm] = {
            **m,
            "build_wall_s": build_wall,
            "build_process_cpu_s": build_cpu,
            "materialize_wall_s": material_wall,
            "materialize_process_cpu_s": material_cpu,
            "expanded_exact_equal": expanded_equal,
            "expanded_sha256": expanded_hash,
            "donor_order_equal": donor_order_equal if arm in candidate_orders else None,
        }
    out["database_arms"] = build_metrics
    if controls:
        debug = git(
            roots[6],
            "ls-files",
            "--debug",
            "--",
            os.fsdecode(controls["intent_path"]),
            env=env,
        )
        flags_line = next(
            (line for line in debug.splitlines() if b"flags:" in line), b""
        )
        flags = int(flags_line.split(b"flags:")[1].strip(), 16) if flags_line else None
        intent = next(
            (entry for entry in manifests[6] if entry[0] == controls["intent_path"]),
            None,
        )
        out["special_cases"] = {
            "intent_to_add": {
                "path": controls["intent_path"].decode(),
                "git_debug_flags_hex": f"{flags:x}" if flags is not None else None,
                "intent_flag_set": bool(flags is not None and flags & 0x20000000),
                "present_in_current_ls_files_manifest": intent is not None,
                "indexed_object_hex": intent[2].hex() if intent else None,
                "note": "The current ls-files parser represents intent-to-add as the empty-blob OID; this model preserves that incumbent row instead of silently dropping it.",
            },
            "unmerged": {
                "path": os.fsdecode(controls["unmerged_path"]),
                "nonzero_stage_rows_omitted": skips[7]["nonzero_stage"],
            },
        }
    out["manifest_digest_collision_checks"] = (
        "SHA-256 bucket followed by exact list equality before encoding; packed manifests are decoded and verified against stored fingerprints and the expanded V5 rows"
    )
    out["candidate_total_process_cpu_s"] = {
        arm: build_metrics[arm]["build_process_cpu_s"]
        + (group_cpu if arm in candidate_orders else 0)
        for arm in build_metrics
    }
    out["candidate_payload_bytes"] = {
        arm: build_metrics[arm]["bytes"] for arm in build_metrics
    }
    shutil.rmtree(fx)
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--repository", type=Path, required=True)
    p.add_argument("--revision", required=True)
    p.add_argument("--cone", default="packages/client-runtime,packages/shared")
    p.add_argument("--worktrees", type=int, default=12)
    p.add_argument("--scratch", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    a.scratch.mkdir(parents=True, exist_ok=True)
    a.output.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "host": {
            "system": os.uname().sysname,
            "release": os.uname().release,
            "machine": os.uname().machine,
        },
        "filesystem": subprocess.check_output(
            ["findmnt", "-n", "-o", "FSTYPE", "-T", str(a.scratch)], text=True
        ).strip(),
        "revision": a.revision,
        "cone": a.cone,
        "worktrees": a.worktrees,
        "case_results": [],
    }
    for case in ("repeated", "diverging"):
        data["case_results"].append(
            run_case(a.repository, a.revision, a.cone, a.worktrees, case, a.scratch)
        )
    a.output.write_text(json.dumps(data, indent=2) + "\n")
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
