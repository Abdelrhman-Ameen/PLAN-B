"""Run the Ramses outage drills. This stops and restores the local Ramses project."""

import json
import os
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from fastapi.testclient import TestClient

from docker_worker.fault_adapter import app
from docker_worker.manage import COMPOSE


PORTS = {"voice": 9001, "internet": 9002, "sms": 9003, "ussd": 9004, "heartbeat": 9000}


def compose(*args, mode="normal"):
    subprocess.run(
        ["docker", *COMPOSE, "--profile", "local", *args],
        check=True,
        env={**os.environ, "VOICE_DEMO_MODE": mode, "RAMSES_GUEST_IP": "127.0.0.1"},
    )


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


def test_compose_profiles():
    for profile in ("local", "vm"):
        guest_ip = "127.0.0.1" if profile == "local" else "192.168.50.2"
        output = subprocess.check_output(
            ["docker", *COMPOSE, "--profile", profile, "config", "--format", "json"],
            env={**os.environ, "RAMSES_GUEST_IP": guest_ip, "COMPOSE_PROFILES": ""},
            text=True,
        )
        services = json.loads(output)["services"]
        expected = set(PORTS) if profile == "local" else set(PORTS) - {"heartbeat"}
        assert set(services) == expected
        for name, service in services.items():
            assert service["environment"]["SERVICE_ID"] == name
            assert service["environment"]["ROLE"] == "primary"
            assert service["image"] == "planb/demo:v1"
            assert service["pull_policy"] == "never"
            assert service["ports"][0]["host_ip"] == guest_ip
            assert int(service["ports"][0]["published"]) == PORTS[name]


def test_ramses_outage_drills():
    verify_service("voice", 9101, "backup")
    compose("up", "-d", "--wait")
    try:
        for service, port in PORTS.items():
            verify_service(service, port)
        for stopped in PORTS:
            if stopped == "heartbeat":
                compose("stop", stopped)
            else:
                with TestClient(app) as client:
                    response = client.post(f"/lab/stop/{stopped}")
                    assert response.status_code == 204, response.text
            verify_stopped(stopped)
            for service, port in PORTS.items():
                if service != stopped:
                    verify_service(service, port)
            compose("up", "-d", "--wait", stopped)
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
