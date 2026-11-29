"""Test the aged standby index proposal against native Git with restored timestamps."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

def trial(base, git):
    with tempfile.TemporaryDirectory(dir=base) as scratch:
        root = Path(scratch)
        env = {"HOME":scratch,"LANG":"C","PATH":"/usr/bin:/bin","GIT_CONFIG_NOSYSTEM":"1",
               "GIT_CONFIG_GLOBAL":os.devnull,"GIT_OPTIONAL_LOCKS":"0"}
        def call(cwd,*args):
            return subprocess.check_output([git,"-C",cwd,*args],env=env,text=True,stderr=subprocess.DEVNULL).strip()
        repo = root / "repo"
        repo.mkdir()
        call(repo,"init","-q")
        (repo/"tracked").write_bytes(b"original\n")
        call(repo,"add","tracked")
        call(repo,"-c","user.name=Test","-c","user.email=test@example.invalid","commit","-qm","fixture")
        slot, dest, normal = (root/n for n in ("slot","dest","normal"))
        call(repo,"worktree","add","--detach","-q",slot,"HEAD")
        before = (slot/"tracked").stat()
        time.sleep(max(0, (before.st_ctime_ns//10**9 + 1.1) - time.time()))
        call(slot,"update-index","-q","--refresh","--force-write-index")
        def mark(p):
            st=p.stat()
            return (st.st_ino,st.st_size,st.st_mode,st.st_mtime_ns,st.st_ctime_ns)
        saved = mark(slot/"tracked")
        # Both worktrees receive their first edit within their publication second.
        time.sleep(max(0, int(time.time())+1.04-time.time()))
        started = int(time.time())
        call(repo,"worktree","move",slot,dest)
        assert mark(dest/"tracked")==saved
        call(repo,"worktree","add","--detach","-q",normal,"HEAD")
        for wt in (dest,normal):
            call(wt,"update-index","-q","--refresh","--force-write-index")
        rows = []
        for wt in (dest,normal):
            p=wt/"tracked"
            st=p.stat()
            p.write_bytes(b"modified\n")
            os.utime(p,ns=(st.st_atime_ns,st.st_mtime_ns))
            assert p.stat().st_size==st.st_size and p.stat().st_mtime_ns==st.st_mtime_ns
            assert call(wt,"hash-object","tracked")!=call(wt,"rev-parse","HEAD:tracked")
            status={}
            for label,config in [("default",[]),("trustctime_false",["-c","core.trustctime=false"]),
                                 ("minimal",["-c","core.checkStat=minimal"])]:
                status[label]=bool(call(wt,*config,"status","--porcelain","--untracked-files=no"))
            rows.append(dict(route="standby" if wt==dest else "stock",detected=status,
                             original_mtime_second=st.st_mtime_ns//10**9,publish_second=started,
                             after_ctime_second=p.stat().st_ctime_ns//10**9))
        assert int(time.time())==started
        return {"git":call(repo,"--version"),"cases":rows}

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("out",type=Path)
    p.add_argument("scratch",type=Path)
    a=p.parse_args()
    result=[trial(a.scratch,git) for git in ("/usr/bin/git","/opt/homebrew/bin/git")]
    a.out.write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result))
