"""Use the same persistent ticket/WebSocket client as the T3 APFS page holdout."""
import json
import subprocess
from contextlib import contextmanager
from pathlib import Path

@contextmanager
def connection(node, env, port, token):
    with subprocess.Popen([node, Path(__file__).with_name("connection.mjs")],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env) as proc:
        def exchange(request):
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())
        try:
            hello=exchange(dict(port=port,token=token))
            assert hello["ready"]
            def call(tag,payload):
                response=exchange(dict(tag=tag,payload=payload))
                result=response["exit"]
                result["labTiming"]=dict(request_reply_ms=response["wall_ms"],
                    connection_pid=hello["pid"],request_id=response["id"])
                return result
            yield call
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
