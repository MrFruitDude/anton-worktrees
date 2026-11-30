"""Measure warm thread navigation after the verified checkout trial."""
import importlib.util
import json
from pathlib import Path

from thread_open import port, service, wait
from thread_open_holdout import insert_transcripts


HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("mac_ui", HERE.parents[1] / "installed-git/t3-macos/ui/run.py")
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)


def measure(checkout, config, root, env, row, block):
    repo = root / "fixture"
    profile = Path(env["T3CODE_HOME"])
    trees = {}
    for record in checkout.git(env, repo, "worktree", "list", "--porcelain", "-z").split("\0\0"):
        fields = dict(line.split(" ", 1) for line in record.split("\0") if " " in line)
        trees[fields.get("branch")] = fields.get("worktree")
    destinations = [Path(trees["refs/heads/" + c["branch"]]).resolve(strict=True) for c in row["creates"]]
    assert len(set(destinations)) == 4 and all(p.is_relative_to(profile) for p in destinations)
    insert_transcripts(profile / "userdata/statev2.sqlite", destinations, 80)
    listen = port()
    url = f"http://127.0.0.1:{listen}"
    argv = [config.t3, "--host", "127.0.0.1", "--port", str(listen), "--base-dir", profile,
            "--no-browser", "--auto-bootstrap-project-from-cwd", "--log-level", "error"]
    with service(argv, root / "ui.log", repo, env) as proc:
        assert wait(url + "/.well-known/t3/environment", proc, attempts=1200)["serverVersion"] == config.server_version
        credential = json.loads(checkout.output(config.t3, "auth", "pairing", "create", "--json",
                                                "--base-dir", profile, env=env))["credential"]
        order = list(range(4)) if block == 1 else list(reversed(range(4)))
        chrome_version, clicks = ui.probe_browser(root, env, url, credential, order,
                                                  chrome="/usr/bin/chromium", node="/usr/bin/node",
                                                  startup_timeout_ms=60000)
    assert len(clicks) == 16
    return dict(chromium=chrome_version, destination_order=order, warmup=clicks[:4], warm=clicks[4:])
