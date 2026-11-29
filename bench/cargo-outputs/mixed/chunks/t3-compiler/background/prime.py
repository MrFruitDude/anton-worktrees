"""One-shot background dispatch into an application-owned private mount namespace."""
import json
import os
from pathlib import Path
import resource
import socket
import subprocess
import sys
import time
import uuid

HERE = Path(__file__).resolve()
PYTHON = "/usr/bin/python3"
SYSTEMD = "/usr/bin/systemd-run"


def mount_namespace():
    return os.readlink("/proc/self/ns/mnt")


def queue(config, runtime_dir):
    """Return immediately with the private job's process handle."""
    env = os.environ | {"XDG_RUNTIME_DIR": str(runtime_dir),
                        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime_dir}/bus"}
    return subprocess.Popen([PYTHON, "-B", HERE, "serve", config], env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def request(endpoint, mount):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(30)
        connection.connect(endpoint)
        hello = dict(namespace=mount_namespace(), lower_is_mount=os.path.ismount(mount),
                     nice=os.getpriority(os.PRIO_PROCESS, 0),
                     io=subprocess.check_output(["/usr/bin/ionice", "-p", str(os.getpid())],
                                                text=True).strip())
        connection.sendall(json.dumps(hello).encode() + b"\n")
        return 0 if connection.recv(1) == b"0" else 1


def run_worker(config):
    with Path(config).open() as handle:
        job = json.load(handle)
    nice = os.getpriority(os.PRIO_PROCESS, 0)
    io = subprocess.check_output(["/usr/bin/ionice", "-p", str(os.getpid())], text=True).strip()
    assert nice == 19 and io == "idle"
    assert mount_namespace() == job["namespace"]
    assert os.path.ismount(job["mount"])
    assert job["mount_dev"] == os.stat(job["mount"]).st_dev
    assert job["mount_inode"] == os.stat(job["mount"]).st_ino
    command = [job["helper"], "warm-exact", job["lower"], job["generation"], job["profile"]]
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.time_ns()
    completed = subprocess.run(command, capture_output=True, text=True, timeout=15)
    ended = time.time_ns()
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    error = ("generation_mismatch" if "different generation or pages" in completed.stderr
             else "helper_failed")
    result = dict(started_ns=started, ended_ns=ended, wall_ms=(ended-started)/1e6,
                  idle_io=io, nice=nice, exit_code=completed.returncode,
                  helper_cpu_s=(after.ru_utime-before.ru_utime)+(after.ru_stime-before.ru_stime),
                  helper_inblock=after.ru_inblock-before.ru_inblock)
    if completed.returncode == 0:
        result["requested_bytes"] = int(completed.stdout)
    else:
        result["reason"] = error
    print(json.dumps(result))


def serve(config):
    job = json.loads(Path(config).read_text())
    root = Path(config).parent
    endpoint = root / "job.sock"
    unit = "anton-idle-prime-" + uuid.uuid4().hex[:12] + ".service"
    result = dict(state="bypass", unit=unit)

    def publish(name, payload):
        temp = root / (name + ".tmp")
        temp.write_text(json.dumps(payload))
        temp.replace(root / name)

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        bound = False
        try:
            assert root.stat().st_mode & 0o077 == 0
            assert mount_namespace() == job["namespace"]
            listener.bind(str(endpoint))
            bound = True
            listener.listen(1)
            listener.settimeout(10)
            started = time.monotonic_ns()
            dispatch = subprocess.run(
                [SYSTEMD, "--user", "--quiet", "--no-block", "--collect", "--unit", unit,
                 "-p", "Type=oneshot", "-p", "Nice=19", "-p", "IOSchedulingClass=idle",
                 "-p", "TimeoutStartSec=30s", PYTHON, "-B", HERE, "request", endpoint, job["mount"]],
                capture_output=True, timeout=5)
            result["dispatch_ms"] = (time.monotonic_ns() - started) / 1e6
            if dispatch.returncode:
                result["reason"] = "systemd_dispatch_failed"
                return
            with listener.accept()[0] as client:
                client.settimeout(4)
                with client.makefile() as reader:
                    service = json.loads(reader.readline(1024))
                result["service"] = dict(outside_mount_namespace=service["namespace"] != job["namespace"],
                                         lower_is_mount=service["lower_is_mount"],
                                         nice=service["nice"], io=service["io"])
                publish("accepted.json", result["service"])
                # This barrier is supplied only by the qualification controller.
                if gate := job.get("test_gate"):
                    deadline = time.monotonic() + 10
                    while not Path(gate).exists() and time.monotonic() < deadline:
                        time.sleep(.001)
                    assert Path(gate).exists()
                worker = subprocess.run(
                    ["/usr/bin/nice", "-n", "19", "/usr/bin/ionice", "-c", "3",
                     PYTHON, "-B", HERE, "worker", config],
                    capture_output=True, text=True, timeout=20, check=True)
                result["worker"] = json.loads(worker.stdout)
                result["state"] = "success" if result["worker"]["exit_code"] == 0 else "bypass"
                client.sendall(b"0" if result["state"] == "success" else b"1")
        except Exception as error:
            result["reason"] = type(error).__name__
        finally:
            if bound:
                endpoint.unlink(missing_ok=True)
            publish("outcome.json", result)


if __name__ == "__main__":
    action, *args = sys.argv[1:]
    if action == "request":
        raise SystemExit(request(*args))
    if action == "serve":
        serve(*args)
    elif action == "worker":
        run_worker(*args)
