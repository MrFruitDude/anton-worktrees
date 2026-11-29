"""Apply the two optional benchmark callbacks to the public packaged-T3 runner."""

from pathlib import Path
import sys

p = Path(sys.argv[1])
s = p.read_text()
a = '(shim / "git").symlink_to(a.rust)'
b = "                deadline = time.monotonic() + 30"
assert s.count(a) == 1 and s.count(b) == 1
s = s.replace(
    a, '(shim / "git").symlink_to(getattr(a,"shell",None) or a.rust)'
).replace(
    b,
    """                if arm == "anton" and i == 0 and getattr(a, "after_warm", None):
                    a.after_warm(repo, state, env)
"""
    + b,
)
needle = 'output(a.rust, "warm", env=env)'
assert s.count(needle) == 1
s = s.replace(
    needle,
    'output(a.rust, "warm", env={**env, "PATH": a.path} if getattr(a, "shell", None) else env)',
)
p.write_text(s)
