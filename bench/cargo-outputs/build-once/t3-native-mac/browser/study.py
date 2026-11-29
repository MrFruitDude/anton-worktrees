"""Open real sidebar threads in isolated Chrome during observed Cargo compilation."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import sys
import urllib.request
import shutil
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from t3_cargo import (
    CRATE_SHA256, NAME, VERSION, SYSTEM_PATH, T3_VERSION, T3_SHA256,
    build, choose_port, clone_id, connection, digest, measure, output, service, write,
)
from thread_open_holdout import insert_transcripts

HERE = Path(__file__).resolve().parent
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
API_MSEC = 1_000_000


@contextmanager
def browser(args, root, env, pairing_url):
    debug_port = choose_port()
    cmd = [CHROME, "--headless", "--window-size=1440,1000", "--no-first-run",
           "--disable-background-networking", "--disable-sync", "--no-proxy-server",
           "--use-mock-keychain", "--disable-gpu", "--disable-renderer-backgrounding",
           "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows",
           "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
           "--remote-debugging-address=127.0.0.1", f"--remote-debugging-port={debug_port}",
           f"--user-data-dir={root/'chrome'}", "about:blank"]
    with (root/"chrome.log").open("wb") as log, subprocess.Popen(
        cmd, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True
    ) as chrome:
        try:
            deadline = time.monotonic() + 15
            while chrome.poll() is None and time.monotonic() < deadline:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json/list",timeout=1) as response:
                        if any(tab["type"] == "page" for tab in json.load(response)):
                            break
                except OSError:
                    pass
                time.sleep(.05)
            else:
                raise RuntimeError("Chrome CDP startup failed")
            with subprocess.Popen([args.node, HERE/"browser.mjs"], env=env, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True) as client:
                def exchange(data):
                    client.stdin.write(json.dumps(data)+"\n")
                    client.stdin.flush()
                    return json.loads(client.stdout.readline())
                try:
                    assert exchange(dict(debugPort=debug_port,pairing=pairing_url))["ready"]
                    def open_thread(index):
                        row=exchange([index,39])
                        assert "error" not in row, row
                        return row
                    yield open_thread
                finally:
                    client.stdin.close()
                    try: client.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        client.kill()
                        client.wait()
        finally:
            if chrome.poll() is None:
                os.killpg(chrome.pid,signal.SIGTERM)
                try: chrome.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(chrome.pid,signal.SIGKILL)
                    chrome.wait()


def trial(root,args,seeded,offset):
    repo,profile,home,seed,registry=(root/name for name in ("fixture","profile","home","seed","registry"))
    env=dict(PATH=f"{args.cargo.parent}:{SYSTEM_PATH}",HOME=str(home),ZDOTDIR=str(home),
             SHELL="/bin/zsh",DO_NOT_TRACK="1",T3CODE_HOME=str(profile),CARGO_HOME=str(registry),
             GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL="/dev/null",LANG="C.UTF-8",
             GIT_AUTHOR_DATE="2000-01-01T00:00:00Z",GIT_COMMITTER_DATE="2000-01-01T00:00:00Z")
    home.mkdir()
    write(home/".zprofile",f"export PATH={env['PATH']}\n")
    shutil.copytree(args.registry,registry)
    def cmd(*cmd,cwd=root,settings=env):
        return output(list(cmd),cwd,settings)

    cmd("git","init","-qb","main",repo)
    write(repo/"Cargo.toml",'[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n'
          f'[dependencies]\n{NAME}="={VERSION}"\n')
    write(repo/"src/main.rs",'use zerocopy::IntoBytes; fn main(){println!("11 {}",[98u8,99].as_bytes()[0]);}\n')
    write(repo/".gitignore","/target/\n")
    cmd("cargo","generate-lockfile","--offline",cwd=repo)
    assert any(r["name"] == NAME and r["checksum"] == CRATE_SHA256
               for r in tomllib.loads((repo/"Cargo.lock").read_text())["package"])
    cmd("git","add",".",cwd=repo)
    cmd("git","-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","-qm","fixture",cwd=repo)
    listen=choose_port()
    scopes=[v for s in ("source-control:write","filesystem:read","orchestration:read","settings:write") for v in ("--scope",s)]
    paths=[]
    native_hits=[]
    with service(args.t3,profile,repo,env,listen,root/"checkout.log") as descriptor:
        assert descriptor["capabilities"]["fastWorktreeCheckout"]
        token=cmd(args.t3,"auth","session","issue",*scopes,"--ttl","15m","--token-only","--base-dir",profile)
        db,=profile.rglob("statev2.sqlite")
        with connection(args.node,env,listen,token) as rpc:
            def call(tag,data):
                result=rpc(tag,data)
                assert result["_tag"]=="Success"
                return result["value"]
            call("server.updateSettings",{"patch":{"fastWorktreeCheckout":True}})
            assert call("server.getSettings",{})["fastWorktreeCheckout"]
            for n in range(4):
                result=call("vcs.createWorktree",dict(cwd=str(repo),refName="main",newRefName=f"bench-{n}",path=None))
                path=Path(result["worktree"]["path"]).resolve(strict=True)
                assert path.parent==profile/"worktrees/fixture"
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    caches = list((profile/"caches/worktree-checkouts").glob("*/*/files/src/main.rs"))
                    if caches:
                        break
                    time.sleep(.02)
                cached, = caches
                local=path/"src/main.rs"
                hit=clone_id(cached)["id"]==clone_id(local)["id"]
                assert hit==(n>0) and cached.stat().st_ino!=local.stat().st_ino
                native_hits.append(hit)
                paths.append(path)
    insert_transcripts(db,paths,40)
    with service(args.t3,profile,repo,env,listen,root/"browser.log"):
        pairing=json.loads(cmd(args.t3,"auth","pairing","create","--json","--base-dir",profile))["credential"]
        with browser(args,root,env,f"http://127.0.0.1:{listen}/pair#token={pairing}") as visit:
            def visits():
                return [visit((offset+i)%4) for i in range(4)]
            visits()
            idle_before=visits()
            prep=None
            builds=[]
            if seeded:
                (root/"prep-witness").mkdir()
                prep,_=build(repo,dict(env,CARGO_BUILD_BUILD_DIR=str(seed),
                                      RUSTC_WRAPPER=str(HERE/"rustc_witness.py"),
                                      WITNESS_DIR=str(root/"prep-witness")),"release",only=True)
            with ThreadPoolExecutor(1) as pool:
                for i in range(4):
                    tree=paths[i]
                    clone=None
                    if seeded:
                        clone,_=measure(["/bin/cp","-cRp",seed,tree/"target"],root,env)
                    witness=root/f"compile-{i}"
                    witness.mkdir()
                    settings=dict(env,RUSTC_WRAPPER=str(HERE/"rustc_witness.py"),WITNESS_DIR=str(witness))
                    future=pool.submit(build,tree,settings,"release")
                    deadline=time.monotonic()+6
                    observed=None
                    while not future.done() and time.monotonic()<deadline:
                        for file in witness.glob("*.json"):
                            try: event=json.loads(file.read_text())
                            except json.JSONDecodeError: continue
                            if "end_ns" not in event and event["crate"] == ("app" if seeded else NAME):
                                observed=event
                                break
                        if observed:
                            break
                        time.sleep(.002)
                    row=visit((offset+i)%4)
                    metrics,_=future.result()
                    events=[json.loads(f.read_text()) for f in witness.glob("*.json")]
                    assert events and all(e["returncode"]==0 for e in events)
                    assert metrics["dependency_fresh"]==seeded
                    click_start=round(row["start_epoch_ms"]*API_MSEC)
                    click_end=round(row["end_epoch_ms"]*API_MSEC)
                    same=[dict(crate=e["crate"],overlap_ns=min(e["end_ns"],click_end)-max(e["start_ns"],click_start))
                          for e in events if min(e["end_ns"],click_end)>max(e["start_ns"],click_start)]
                    result=cmd(tree/"target/release/app",cwd=tree)
                    assert result=="11 98" and not cmd("git","status","--porcelain",cwd=tree)
                    builds.append(dict(click=row, overlap=same, compiler_events=events,
                                       trigger=observed,build=metrics,clone=clone,output=result))
            idle_after=visits()
    return dict(arm="seed" if seeded else "stock",native_hits=native_hits,offset=offset,
                prep=prep, idle_before=idle_before,idle_after=idle_after,active=builds)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for flag in ("t3","cargo","node","registry","parent","output"):
        parser.add_argument("--"+flag,type=Path,required=True)
    args=parser.parse_args()
    version=output([args.t3,"--version"],args.parent,os.environ)
    assert version==T3_VERSION and digest(args.t3)==T3_SHA256
    result=dict(t3=version,t3_sha256=T3_SHA256,
                chrome=output([CHROME,"--version"],args.parent,os.environ),
                cargo=output([args.cargo,"-V"],args.parent,os.environ), runs=[])
    for i,seeded in enumerate((False,True,True,False)):
        with tempfile.TemporaryDirectory(dir=args.parent) as tmp:
            root=Path(tmp)
            try:
                row=trial(root,args,seeded,0 if i<2 else 2)
            except Exception:
                for name in ("checkout.log","browser.log","chrome.log"):
                    path=root/name
                    if path.exists():
                        # Preserve categories and counts, never pairing credentials.
                        print(name, len(path.read_bytes()), "bytes", flush=True)
                raise
            result["runs"].append(row)
            args.output.write_text(json.dumps(result,indent=2)+"\n")
            print(row["arm"],sum(bool(e["overlap"]) for e in row["active"]),flush=True)


if __name__=="__main__":
    main()
