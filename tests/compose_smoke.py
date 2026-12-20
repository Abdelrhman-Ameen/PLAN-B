"""Run the Ramses outage drills. This stops and restores the local Ramses project."""

import json
import os
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from docker_worker.manage import COMPOSE


PORTS = {"voice": 9001, "internet": 9002, "heartbeat": 9000}


def compose(*args, mode="normal"):
    subprocess.run(["docker", *COMPOSE, *args], check=True, env={**os.environ, "VOICE_DEMO_MODE": mode})


def request(port, path):
    with urlopen(f"http://127.0.0.1:{port}{path}", timeout=2) as response:
        assert response.status == 200
        return json.load(response)


def verify_service(service, port, role="primary"):
    for path in ("/health", "/"):
        identity = request(port, path)
        assert identity == {"service_id": service, "role": role}, identity
    print(f"{service} {role} on {port}: /health and / returned 200", flush=True)


def verify_stopped(service):
    port = PORTS[service]
    try:
        request(port, "/health")
    except HTTPError as exc:
        raise AssertionError(f"{service} on {port} still returned HTTP {exc.code}") from exc
    except (URLError, ConnectionError):
        print(f"{service} on {port}: unreachable", flush=True)
        return
    raise AssertionError(f"{service} on {port} is still answering")


def test_ramses_outage_drills():
    verify_service("voice", 9101, "backup")
    compose("up", "-d", "--wait")
    try:
        for service, port in PORTS.items():
            verify_service(service, port)
        for stopped in PORTS:
            compose("stop", stopped)
            verify_stopped(stopped)
            for service, port in PORTS.items():
                if service != stopped:
                    verify_service(service, port)
            compose("start", stopped)
            compose("up", "-d", "--wait")
            verify_service(stopped, PORTS[stopped])

        compose("up", "-d", "--wait", "voice", mode="slow")
        started = time.monotonic()
        assert request(PORTS["voice"], "/health")["service_id"] == "voice"
        elapsed = time.monotonic() - started
        assert elapsed >= 0.7, elapsed
        print(f"voice slow health: 200 in {elapsed:.3f}s", flush=True)

        compose("down")
        for service in PORTS:
            verify_stopped(service)
        verify_service("voice", 9101, "backup")
    finally:
        compose("up", "-d", "--wait")
    for service, port in PORTS.items():
        verify_service(service, port)
