import json
import subprocess
import time
from contextlib import contextmanager
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


IMAGE = "planb/demo:v1"


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


@contextmanager
def container(service, role, port, mode):
    container_id = docker(
        "run", "--detach", "--rm", "--pull=never",
        "--cpus=1", "--memory=512m", "--label=planb.smoke-test=true",
        "--publish", f"127.0.0.1:{port}:8080",
        "--env", f"SERVICE_ID={service}", "--env", f"ROLE={role}",
        "--env", f"DEMO_MODE={mode}", IMAGE,
    )
    try:
        yield container_id
    finally:
        docker("stop", "--time=1", container_id)


def request(port, path):
    with urlopen(f"http://127.0.0.1:{port}{path}", timeout=2) as response:
        return response.status, json.load(response)


def wait_for_response(port):
    deadline = time.monotonic() + 10
    while True:
        try:
            request(port, "/health")
        except HTTPError as error:
            error.close()
        except (URLError, OSError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)
            continue
        return


def smoke_test(service, role, port, mode="normal"):
    with container(service, role, port, mode) as container_id:
        details = json.loads(docker("inspect", container_id))[0]
        assert details["Config"]["Image"] == IMAGE
        assert details["HostConfig"]["NanoCpus"] == 1_000_000_000
        assert details["HostConfig"]["Memory"] == 512 * 1024 * 1024
        assert details["HostConfig"]["PortBindings"]["8080/tcp"] == [
            {"HostIp": "127.0.0.1", "HostPort": str(port)}
        ]
        wait_for_response(port)

        for path in ("/health", "/"):
            started = time.monotonic()
            try:
                status, body = request(port, path)
            except HTTPError as error:
                with error:
                    status, body = error.code, json.load(error)
            elapsed = time.monotonic() - started

            assert status == (503 if mode == "unavailable" else 200)
            assert body["service_id"] == service
            assert body["role"] == role
            if mode == "slow":
                assert elapsed >= 0.7, elapsed
            print(f"{service} {role} {mode} {path}: {status} ({elapsed:.3f}s)")


if __name__ == "__main__":
    smoke_test("voice", "backup", 9101)
    smoke_test("voice", "primary", 9001)
    smoke_test("internet", "primary", 9002, "slow")
    smoke_test("heartbeat", "primary", 9000, "unavailable")
