"""Install a versioned user service and an optional Git PATH adapter."""

import fcntl
import hashlib
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile

FILES = (
    "strata.py",
    "seed.py",
    "linux_worker.py",
    "discovery.py",
    "installation.py",
    "git-dispatch.c",
)
LABEL = "io.github.strata-worktrees.maintenance"
UNIT = "strata-worktrees"
MARKER = "# Managed by strata-worktrees\n"


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def replace_link(path, dest):
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(path):
        if path.is_symlink() and path.readlink() == dest:
            return
        raise FileExistsError("existing installation path: " + str(path))
    path.symlink_to(dest)


def systemd_arg(value):
    return (
        '"'
        + str(value)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("%", "%%")
        .replace("$", "$$")
        + '"'
    )


def service_path(state):
    # Capture the selected Git installation without retaining temporary shell
    # entries, the Strata adapter, or unrelated language-tool directories.
    adapter = state / "bin/git"
    for directory in os.get_exec_path():
        candidate = Path(directory or ".") / "git"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            if adapter.is_file() and candidate.samefile(adapter):
                continue
            paths = [
                str(candidate.absolute().parent),
                "/usr/bin",
                "/bin",
                "/usr/sbin",
                "/sbin",
            ]
            return os.pathsep.join(dict.fromkeys(paths))
    raise RuntimeError("native git missing from PATH")


def service_files(state):
    exe = state / "current/strata.py"
    if sys.platform == "darwin":
        p = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
        body = dict(
            Label=LABEL,
            ProgramArguments=[sys.executable, str(exe), "maintain"],
            EnvironmentVariables={
                "STRATA_HOME": str(state),
                "PATH": service_path(state),
            },
            StartInterval=900,
            RunAtLoad=True,
            ProcessType="Background",
            Nice=15,
        )
        return {p: plistlib.dumps(body)}
    d = Path.home() / ".config/systemd/user"
    service = (
        MARKER
        + "[Unit]\nDescription=Strata Git worktree maintenance\n[Service]\nType=oneshot\n"
        + "ExecStart="
        + systemd_arg(sys.executable)
        + " "
        + systemd_arg(exe)
        + " maintain\n"
        + "Environment="
        + systemd_arg("STRATA_HOME=" + str(state))
        + " "
        + systemd_arg("PATH=" + service_path(state))
        + "\nNice=15\nIOSchedulingClass=idle\n"
    )
    timer = (
        MARKER
        + "[Unit]\nDescription=Periodic Git worktree maintenance\n[Timer]\nOnStartupSec=1min\n"
        + "OnUnitInactiveSec=15min\n[Install]\nWantedBy=timers.target\n"
    )
    return {
        d / (UNIT + ".service"): service.encode(),
        d / (UNIT + ".timer"): timer.encode(),
    }


def owned(path):
    if path.is_symlink():
        return False
    if path.suffix == ".plist":
        return plistlib.loads(path.read_bytes()).get("Label") == LABEL
    return path.read_bytes().startswith(MARKER.encode())


def services(state, install):
    files = service_files(state)
    for p in files:
        if os.path.lexists(p):
            if not owned(p):
                raise ValueError("service name collision: " + str(p))
            installed = p.read_bytes()
            if p.suffix == ".plist" and plistlib.loads(installed).get(
                "EnvironmentVariables", {}
            ).get("STRATA_HOME") != str(state):
                raise ValueError("service belongs to another state directory")
            if (
                p.suffix == ".service"
                and systemd_arg("STRATA_HOME=" + str(state)).encode() not in installed
            ):
                raise ValueError("service belongs to another state directory")
    if sys.platform == "darwin":
        p = next(iter(files))
        domain = f"gui/{os.getuid()}"
        loaded = (
            subprocess.run(
                ["launchctl", "print", domain + "/" + LABEL], capture_output=True
            ).returncode
            == 0
        )
        if loaded and (not install or not p.exists() or p.read_bytes() != files[p]):
            subprocess.run(["launchctl", "bootout", domain + "/" + LABEL], check=True)
            loaded = False
        if install:
            atomic(p, files[p])
            if not loaded:
                subprocess.run(["launchctl", "bootstrap", domain, p], check=True)
        elif p.exists():
            p.unlink()
    else:
        env = os.environ.copy()
        if (
            not env.get("XDG_RUNTIME_DIR")
            and Path(f"/run/user/{os.getuid()}/bus").is_socket()
        ):
            env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"

        def ctl(*args):
            subprocess.run(["systemctl", "--user", *args], env=env, check=True)

        if install:
            for p, body in files.items():
                atomic(p, body)
            ctl("daemon-reload")
            ctl("enable", "--now", UNIT + ".timer")
            ctl("start", UNIT + ".service")
        else:
            if any(p.exists() for p in files):
                ctl("disable", "--now", UNIT + ".timer")
                ctl("stop", UNIT + ".service")
                for p in files:
                    p.unlink(missing_ok=True)
                ctl("daemon-reload")


def shell_line(state):
    prefix = shlex.quote(str(state / "bin"))
    return (
        f'case ":$PATH:" in ":"{prefix}":"*) ;; *) export PATH={prefix}:"$PATH" ;; esac'
    )


def manage(action, state, src):
    home = Path.home()
    command = home / ".local/bin/strata-worktrees"
    if action in ("enable-shell", "disable-shell"):
        if action == "enable-shell" and not (state / "bin/git").is_file():
            raise RuntimeError("install first")
        shell_setup(state, action == "enable-shell")
        return
    if action == "uninstall":
        if command.is_symlink() and command.readlink() != state / "current/strata.py":
            raise ValueError("another Strata installation owns the user command")
        services(state, False)
        shell_setup(state, False)
        for p, target in (
            (command, state / "current/strata.py"),
            (state / "bin/git", state / "current/git"),
        ):
            if p.is_symlink() and p.readlink() == target:
                p.unlink()
        print(
            "Service and commands removed. Repository settings and private cached seeds are retained."
        )
        return
    h = hashlib.sha256()
    for name in FILES:
        h.update((src / name).read_bytes())
    versions = state / "versions"
    versions.mkdir(exist_ok=True)
    release = versions / h.hexdigest()[:16]
    if not release.exists():
        with tempfile.TemporaryDirectory(dir=versions) as t:
            new = Path(t) / "release"
            new.mkdir()
            for name in FILES:
                shutil.copy2(src / name, new / name)
            subprocess.run(
                [
                    "cc",
                    "-std=gnu11",
                    "-O2",
                    "-Wall",
                    "-Wextra",
                    "-o",
                    new / "git",
                    new / "git-dispatch.c",
                ],
                check=True,
            )
            new.rename(release)
    with tempfile.TemporaryDirectory(dir=state) as d:
        link = Path(d) / "current"
        link.symlink_to(release)
        os.replace(link, state / "current")
    replace_link(command, state / "current/strata.py")
    replace_link(state / "bin/git", state / "current/git")
    services(state, True)
    print(f"Installed {command}. For new Git processes use: {shell_line(state)}")


def shell_setup(state, enable):
    shell = Path(os.environ.get("SHELL", "/bin/bash")).name
    h = Path.home()
    if shell == "zsh":
        d = Path(os.environ.get("ZDOTDIR", h))
        profiles = [d / ".zprofile", d / ".zshrc"]
    elif shell == "bash":
        login = next(
            (
                h / p
                for p in (".bash_profile", ".bash_login", ".profile")
                if (h / p).exists()
            ),
            h / ".profile",
        )
        profiles = [login, h / ".bashrc"]
    else:
        if not enable:
            return
        raise ValueError(
            "Add the private bin directory to your shell PATH: " + str(state / "bin")
        )
    marker = "# strata-worktrees user PATH"
    section = "\n" + marker + "\n" + shell_line(state) + "\n# end strata-worktrees\n"
    for path in profiles:
        if not enable and (not path.is_file() or marker not in path.read_text()):
            continue
        if path.is_symlink() or (
            path.exists() and (path.stat().st_uid != os.getuid() or not path.is_file())
        ):
            raise ValueError("configure PATH manually in " + str(path))
        # Keep the profile's inode, ACLs, extended attributes and other metadata.
        fd = os.open(
            path, os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT if enable else 0), 0o600
        )
        with os.fdopen(fd, "r+b") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise ValueError("configure PATH manually in " + str(path))
            old = stream.read()
            block = section.encode()
            if marker.encode() in old and block not in old:
                raise ValueError("custom strata-worktrees PATH block in " + str(path))
            if enable and block not in old:
                stream.write(block)
            elif not enable and block in old:
                offset = old.index(block)
                stream.seek(offset)
                stream.write(old[offset + len(block) :])
                stream.truncate()
            else:
                continue
            stream.flush()
            os.fsync(stream.fileno())
