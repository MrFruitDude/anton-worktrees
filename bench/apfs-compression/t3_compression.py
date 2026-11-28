"""Change the representation of only the private cache in a disposable T3 profile."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import stat
import sys
import subprocess
import tempfile
from types import SimpleNamespace
from measure import Image
from pages import Probe
from file_reads import measure_reads
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "results/checkout-macos-rc2/harness/t3"))
from t3_builtin_cache import trial

NATIVE_GIT = "/opt/homebrew/bin/git"


def native_env(home):
    return dict(HOME=str(home), PATH="/opt/homebrew/bin:/usr/bin:/bin", LANG="C",
                GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")


def prepare(path, archive):
    env = dict(HOME=str(path.parent),PATH='/usr/bin:/bin',LANG='C',GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL='/dev/null')
    def call(*args): subprocess.run(args,env=env,check=True,capture_output=True)
    call('/usr/bin/git','init','-qb','main',path)
    call('/usr/bin/tar','-xzf',archive,'-C',path)
    (path/'random.bin').write_bytes(hashlib.shake_256(b'Anton incompressible control').digest(1<<20))
    first=sorted(path.rglob('*.ts'))[0]
    first.chmod(0o755)
    (path/'link').symlink_to(first.relative_to(path))
    call('/usr/bin/git','-C',path,'add','.')
    call('/usr/bin/git','-C',path,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture')


def native_link_mode(repo, scratch):
    probe = scratch / "mode-probe"
    probe.mkdir()
    env = native_env(scratch) | {"GIT_INDEX_FILE": str(scratch / "mode-probe.index")}
    git = [NATIVE_GIT, "-C", repo]
    subprocess.run([*git, "read-tree", "HEAD"], env=env, check=True)
    subprocess.run([*git, "checkout-index", f"--prefix={probe}/", "--", "link"], env=env, check=True)
    link = probe / "link"
    assert link.readlink() == (repo / "link").readlink()
    return stat.S_IMODE(link.lstat().st_mode)


def permissions(root):
    result = {}
    for path in [root, *root.rglob("*")]:
        mode = path.lstat().st_mode
        result[path.relative_to(root)] = (stat.S_IFMT(mode), stat.S_IMODE(mode))
    return result


def restored_mtime_edits(repo, checkouts, cache, home):
    relative = (repo / "link").readlink()
    original = (repo / relative).read_bytes()
    changed = bytes([original[0] ^ 1]) + original[1:]
    payloads = [marker.parent / "files" for marker in cache.glob("*/*/directories")
                if (marker.parent / "index").is_file()]
    assert len(payloads) == 1
    env = native_env(home)
    statuses = []
    for index in (0, 1):
        target = checkouts[index] / relative
        old = target.stat()
        with target.open("r+b") as handle:
            handle.write(changed[:1])
            handle.flush()
            os.fsync(handle.fileno())
        os.utime(target, ns=(old.st_atime_ns, old.st_mtime_ns))
        new = target.stat()
        assert (new.st_size, new.st_mtime_ns) == (old.st_size, old.st_mtime_ns)
        assert new.st_ctime_ns != old.st_ctime_ns and target.read_bytes() == changed
        status = subprocess.check_output(
            [NATIVE_GIT, "-C", checkouts[index], "status", "--porcelain=v1", "-z"],
            env=env,
        )
        assert status == b" M " + os.fsencode(relative) + b"\0"
        statuses.append(status)
        untouched = [repo, *payloads, *checkouts[index + 1:]]
        assert all((root / relative).read_bytes() == original for root in untouched)
    return {"cold_and_warm_status_equal": statuses[0] == statuses[1],
            "same_size": True, "mtime_restored": True, "source_cache_and_peers_unchanged": True}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ('fixture','t3','output'):
        parser.add_argument('--'+arg,type=Path,required=True)
    parser.add_argument('--measure-io',action='store_true')
    parser.add_argument('--file-reads', action='store_true', help='measure ordinary reads after checkout')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--stream', action='store_true', help='compare CPIO-to-ditto with the native cache')
    modes.add_argument('--compare-streams', action='store_true', help='compare both streaming extractors')
    parser.add_argument('--chromium', type=Path)
    parser.add_argument('--chromedriver', type=Path)
    a=parser.parse_args()
    if bool(a.chromium) != bool(a.chromedriver):
        parser.error('supply both Chromium and ChromeDriver')
    probe=Probe()
    answer=dict(runs=[],t3_sha256=hashlib.sha256(a.t3.read_bytes()).hexdigest())
    with tempfile.TemporaryDirectory(dir=a.output.resolve().parent) as tmp:
        work=Path(tmp)
        repo=work/'fixture'
        prepare(repo,a.fixture.resolve())
        link_mode = native_link_mode(repo, work)
        file_count = len(list(repo.rglob('*.ts')))
        assert file_count in (256, 1615)
        answer['typescript_files'] = file_count
        candidate = 'streamed' if a.stream else 'compressed'
        arms = ('builtin', 'streamed', 'direct') if a.compare_streams else ('builtin', candidate)
        for pair,order in enumerate([arms, tuple(reversed(arms))]):
            for arm in order:
                with tempfile.TemporaryDirectory(dir=work) as cell:
                    image=Image(Path(cell))
                    try:
                        image.attach()
                        top=image.mount
                        (top/'.metadata_never_index').touch()
                        trace=dict(checkout_compressed=[], permissions=[])
                        probe.control(top)
                        control=probe.control_data
                        shim = Path(cell)/'shim'
                        shim.mkdir()
                        helper = Path(__file__).with_name('cache_stage.py').resolve()
                        log = Path(cell)/'stage.json'
                        cache = top/'profile/caches/worktree-checkouts'
                        native=NATIVE_GIT
                        # The normal T3 binary owns all validation and publication. Only the
                        # private Git materialization call receives the alternate representation.
                        wrapper = ('#!/bin/sh\ncase "${GIT_INDEX_FILE:-}" in '+shlex.quote(str(cache))+
                            '/*/.staging-*/index) exec '+shlex.join([sys.executable,str(helper),str(cache),str(log),arm,native,oct(link_mode)])+
                            ' "$@";;\nesac\nexec '+shlex.quote(native)+' "$@"\n')
                        (shim/'git').write_text(wrapper)
                        (shim/'git').chmod(0o755)
                        checkouts = []
                        cold_modes = {}
                        def after(i,path):
                            nonlocal cold_modes
                            checkouts.append(path)
                            files = list(path.rglob('*.ts'))
                            assert len(files) == file_count
                            count = sum(bool(p.stat().st_flags & 32) for p in files)
                            expected = json.loads(log.read_text())['compressed'] if i else 0
                            assert count == expected and (not i or arm == 'builtin' or count > 0), (i, count, expected)
                            trace['checkout_compressed'].append(count)
                            assert not (path/'random.bin').stat().st_flags & 32
                            observed = permissions(path)
                            if i == 0:
                                cold_modes = observed
                            assert observed[Path("link")] == (stat.S_IFLNK, link_mode)
                            differences = [relative for relative in observed.keys() | cold_modes.keys()
                                           if observed.get(relative) != cold_modes.get(relative)]
                            assert not differences, (i, [(p, cold_modes.get(p), observed.get(p)) for p in differences[:8]])
                            trace['permissions'].append(dict(
                                root=oct(observed[Path(".")][1]),
                                directories=sum(kind == stat.S_IFDIR for kind, _ in observed.values()) - 1,
                                regular_files=sum(kind == stat.S_IFREG for kind, _ in observed.values()),
                                symlinks=sum(kind == stat.S_IFLNK for kind, _ in observed.values()),
                                link=oct(link_mode), random_control=oct(observed[Path("random.bin")][1]),
                            ))
                        params=SimpleNamespace(t3=a.t3.resolve(),node='/opt/homebrew/bin/node',path=str(shim)+':/opt/homebrew/bin:/usr/bin:/bin',
                                      fixture_repo=repo,mixed=False,persistent=True,cache_sample_paths=[Path("random.bin")],after_probe=after)
                        if a.measure_io:
                            def sample_phase(position,pid):
                                # ps time includes the T3 process itself; children are excluded.
                                cpu=subprocess.check_output(['/bin/ps','-p',str(pid),'-o','time='],text=True).strip()
                                counts=probe.counters(top)
                                trace.setdefault('snapshots',[]).append(dict(position=position,device=counts,t3_process_cpu=cpu))
                            params.phase_sample=sample_phase
                        if a.chromium:
                            from thread_open import browser, service, wait
                            from thread_open_holdout import insert_transcripts
                            def navigate(command, env, url, source, profile, db, trees):
                                insert_transcripts(db, trees, 64)
                                # Browser profiles live outside the measured volume.
                                browser_root = Path(cell) / 'browser'
                                browser_root.mkdir()
                                settings = SimpleNamespace(chromedriver=str(a.chromedriver.resolve()),
                                    chromium=str(a.chromium.resolve()), messages=64,
                                    browser_script=Path(__file__).resolve().parents[1]/'thread_open.js')
                                with service(command, browser_root/'server.log', source, env) as server:
                                    wait(url+'/.well-known/t3/environment', server)
                                    credential = subprocess.check_output(
                                        [a.t3.resolve(), 'auth', 'pairing', 'create', '--json', '--base-dir', profile], env=env)
                                    cold, warm = browser(settings, browser_root, env, url, json.loads(credential)['credential'], 24)
                                    for click in cold + warm:
                                        assert click['href'].split('?', 1)[0].endswith('/fixture-' + str(click['thread']))
                                    return cold, warm
                            params.browser_trial = navigate
                        r=trial(params,top,'builtin',image.sample)
                        if a.chromium:
                            trace['browser'] = {key: [{'thread': click['thread'], 'ms': click['ms']} for click in r[key]]
                                                for key in ['cold', 'warm']}
                        if a.file_reads:
                            trace['file_reads'] = measure_reads(repo, checkouts[1], image, probe)
                        trace["restored_mtime_edit"] = restored_mtime_edits(top/'fixture', checkouts, cache, work)
                        trace["build"]=json.loads(log.read_text())
                        rows=[]
                        for c in r['creates']:
                            rows.append({k:c[k] for k in ('index','ms','first_status_ms','second_status_ms','status','checksum','storage')})
                        answer['runs'].append(dict(pair=pair,arm=arm,trace=trace,records=rows,whole=r['whole_volume'],
                                       readiness_ms=r['after_first_response_to_cache_observed_ms'],counter_control=control))
                        a.output.write_text(json.dumps(answer,indent=2)+'\n')
                        print(pair,arm,r['whole_volume'],trace,flush=True)
                    finally:
                        image.detach()

if __name__=='__main__': main()
