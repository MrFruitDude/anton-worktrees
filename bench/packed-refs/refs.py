import json, os, subprocess, tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as s:
    root = Path(s)
    env = dict(
        HOME=s,
        PATH=os.environ["PATH"],
        LANG="C",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
    )

    def cmd(*args):
        return subprocess.run(["git", "-C", root, *args], env=env, capture_output=True)

    cmd("init", "-q", "-b", "main").check_returncode()
    cmd(
        "-c",
        "user.name=A",
        "-c",
        "user.email=a@example.invalid",
        "commit",
        "-qm",
        "initial",
        "--allow-empty",
    ).check_returncode()
    head = cmd("rev-parse", "HEAD").stdout.decode().strip()
    cmd(
        "-c",
        "user.name=A",
        "-c",
        "user.email=a@example.invalid",
        "commit",
        "-qm",
        "second",
        "--allow-empty",
    ).check_returncode()
    second = cmd("rev-parse", "HEAD").stdout.decode().strip()
    packed = root / ".git/packed-refs"
    rows = []
    for name, identity in [
        ("normal", head),
        ("invalid-name", "a..bad"),
        ("alias-name", "unrelated"),
        ("missing-object", head),
        ("hidden", head),
        ("long", "f" * 64),
        ("nested", "alias/other"),
        ("unrelated-tag", None),
    ]:
        ref = f"refs/replace/{identity}" if identity else "refs/tags/control"
        oid = "1" * 40 if name == "missing-object" else second
        for sym in (True, False):
            for hiding in (False, True):
                if hiding:
                    cmd(
                        "config", "transfer.hideRefs", "refs/replace"
                    ).check_returncode()
                else:
                    cmd("config", "--unset-all", "transfer.hideRefs")
                path = root / ".git" / ref
                if sym:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("ref: refs/heads/main\n")
                else:
                    packed.write_text(
                        f"# pack-refs with: peeled fully-peeled sorted\n{oid} {ref}\n"
                    )
                args = [
                    "rev-parse",
                    "--path-format=absolute",
                    "--git-common-dir",
                    "--git-path",
                    "hooks",
                    "--git-path",
                    "info/attributes",
                    "main^{commit}",
                    "main^{tree}",
                    "--symbolic-full-name",
                    "main",
                    "--glob=refs/replace/*",
                ]
                res = cmd(*args)
                guarded = bool(
                    res.returncode
                    or res.stderr
                    or len(res.stdout.splitlines()) != 6
                    or (root / ".git/refs/replace").exists()
                )
                rows.append(
                    dict(
                        name=name,
                        loose_symbolic=sym,
                        hide_refs=hiding,
                        guarded=guarded,
                        rc=res.returncode,
                        extra_rows=max(0, len(res.stdout.splitlines()) - 6),
                        diagnostic=bool(res.stderr),
                    )
                )
                if sym:
                    path.unlink()
                    while path.parent != root / ".git/refs" and not list(
                        path.parent.iterdir()
                    ):
                        path = path.parent
                        path.rmdir()
                else:
                    packed.unlink()
    print(json.dumps(rows, indent=2))
