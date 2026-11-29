"""Benchmark adapter. The private test caller establishes its worktree and Git opt-in."""

import subprocess
import time


def elapsed(start):
    return (time.monotonic_ns() - start) / 1e6


def obtain(cli, repo, admin, reference, git):
    started = time.monotonic_ns()
    startup_ms = 0.0
    try:
        # The daemon belongs to the long-lived benchmark process, independently
        # of the T3 command. Check the socket before starting a new daemon.
        if not (admin / "fsmonitor--daemon.ipc").is_socket():
            try:
                git(repo, "fsmonitor--daemon", "start")
            except subprocess.CalledProcessError:
                git(repo, "fsmonitor--daemon", "status")
            startup_ms = elapsed(started)
        result = subprocess.run(
            [cli, admin], capture_output=True, timeout=3, check=True
        )
    except (OSError, subprocess.SubprocessError) as err:
        # Keep the established Git-issued token path for unsupported layouts,
        # missing sockets, old protocol versions, exits and timeouts.
        extension, data = reference(repo, admin)
        return extension, {
            **data,
            "source": "git",
            "fallback": type(err).__name__,
            "elapsed_ms": elapsed(started),
        }
    return result.stdout, {
        "daemon_ms": startup_ms,
        "token_ms": elapsed(started) - startup_ms,
        "source": "socket",
        "elapsed_ms": elapsed(started),
    }
