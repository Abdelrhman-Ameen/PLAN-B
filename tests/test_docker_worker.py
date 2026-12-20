import json
from concurrent.futures import ThreadPoolExecutor
from http.client import IncompleteRead
from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest
import requests
from fastapi.testclient import TestClient

from docker_worker.api import create_app
from docker_worker.runtime import DockerRuntime, Service, probe


INCIDENT = {"incident_id": "cfa506f7-3473-4131-9b59-8387a40860c6", "service_id": "voice"}
IMAGE = "planb/demo:v1"


class FakeDocker:
    def __init__(self):
        self.container = None
        self.image_exists = True
        self.port_conflict = False
        self.run_calls = 0
        self.removed = []

    def __call__(self, args, timeout):
        if args[:2] == ("container", "inspect"):
            if self.container is None:
                return CompletedProcess(args, 1, "", "Error: No such container")
            return CompletedProcess(args, 0, json.dumps([self.container]), "")
        if args[:2] == ("image", "inspect"):
            assert args[2] == IMAGE
            return CompletedProcess(args, 0 if self.image_exists else 1, "[]", "No such image")
        if args[0] == "run":
            assert "--pull=never" in args
            assert args[args.index("--cpus") + 1] == "1"
            assert args[args.index("--memory") + 1] == "512m"
            assert args[args.index("--publish") + 1] == "127.0.0.1:9101:8080"
            labels = dict(args[i + 1].split("=", 1) for i, value in enumerate(args) if value == "--label")
            self.run_calls += 1
            self.container = {
                "Id": "owned-id",
                "Config": {"Labels": labels, "Image": IMAGE},
                "HostConfig": {"NanoCpus": 1_000_000_000, "Memory": 512 * 1024 * 1024},
                "State": {"Running": not self.port_conflict},
                "NetworkSettings": {"Ports": {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "9101"}]}},
            }
            if self.port_conflict:
                return CompletedProcess(args, 1, "", "Bind for 127.0.0.1:9101 failed: port is already allocated")
            return CompletedProcess(args, 0, "owned-id", "")
        assert args[:2] == ("container", "rm")
        self.removed.append(args[-1])
        self.container = None
        return CompletedProcess(args, 0, "", "")


def client_for(cli, health=200, service_id="voice", request=None):
    def fake_probe(url, timeout):
        if url.endswith("/health"):
            return health, b""
        return 200, json.dumps({"service_id": service_id, "role": "backup"}).encode()

    runtime = DockerRuntime(cli=cli, request=request or fake_probe, startup_timeout=0.5)
    return TestClient(create_app({"voice": Service(IMAGE, 1, 512, 9101)}, runtime))


def test_concurrent_recovery_creates_one_container_and_release_is_repeatable():
    cli = FakeDocker()
    with client_for(cli) as client, ThreadPoolExecutor(max_workers=2) as executor:
        requests = [executor.submit(client.post, "/recover", json=INCIDENT) for _ in range(2)]
        results = [request.result().json() for request in requests]
        assert results == [{
            "incident_id": INCIDENT["incident_id"], "status": "ready", "backup_url": "http://127.0.0.1:9101"
        }] * 2
        assert cli.run_calls == 1
        another_incident = dict(INCIDENT, incident_id="cfa506f7-3473-4131-9b59-8387a40860c7")
        assert client.post("/recover", json=another_incident).json()["status"] == "failed"
        assert client.post("/release", json=another_incident).status_code == 409
        assert client.post("/release", json=INCIDENT).status_code == 204
        assert client.post("/release", json=INCIDENT).status_code == 204
        assert cli.removed == ["owned-id"]


def test_unhealthy_or_wrong_identity_never_returns_ready():
    for health, service_id in [(503, "voice"), (200, "internet")]:
        cli = FakeDocker()
        with client_for(cli, health, service_id) as client:
            result = client.post("/recover", json=INCIDENT).json()
        assert result["status"] == "failed"
        assert "did not become healthy" in result["error"]
        assert cli.removed == ["owned-id"]


def test_missing_image_and_port_conflict_report_errors():
    cli = FakeDocker()
    cli.image_exists = False
    with client_for(cli) as client:
        result = client.post("/recover", json=INCIDENT).json()
        assert result["status"] == "failed"
        assert "Local image" in result["error"]
        assert cli.run_calls == 0
        cli.image_exists = True
        cli.port_conflict = True
        result = client.post("/recover", json=INCIDENT).json()
        assert result["status"] == "failed"
        assert "port is already allocated" in result["error"]
        assert cli.removed == ["owned-id"]


def test_unmanaged_container_is_preserved_and_unknown_service_is_rejected():
    cli = FakeDocker()
    cli.container = {"Id": "unrelated-id", "Config": {"Labels": {}}, "State": {"Running": True}}
    with client_for(cli) as client:
        assert client.post("/recover", json=dict(INCIDENT, service_id="internet")).status_code == 404
        assert "unmanaged" in client.post("/recover", json=INCIDENT).json()["error"]
        assert client.post("/release", json=INCIDENT).status_code == 409
    assert cli.container["Id"] == "unrelated-id"
    assert not cli.removed


@pytest.mark.parametrize("interrupted_path", ["/health", "/"])
def test_interrupted_response_returns_failure_and_removes_failed_start(interrupted_path):
    cli = FakeDocker()

    def request(url, timeout):
        if url.endswith(interrupted_path):
            raise IncompleteRead(b"{", 10)
        return 200, b""

    with client_for(cli, request=request) as client:
        response = client.post("/recover", json=INCIDENT)
    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    assert "IncompleteRead" in response.json()["error"]
    assert cli.removed == ["owned-id"]
    assert cli.container is None


@pytest.mark.parametrize(("field", "value"), [("NanoCpus", 500_000_000), ("Memory", 256 * 1024 * 1024)])
def test_existing_container_with_changed_resource_limits_is_rejected(field, value):
    cli = FakeDocker()
    with client_for(cli) as client:
        assert client.post("/recover", json=INCIDENT).json()["status"] == "ready"
        cli.container["HostConfig"][field] = value
        result = client.post("/recover", json=INCIDENT).json()
    assert result["status"] == "failed"
    assert "does not match configuration" in result["error"]
    assert cli.run_calls == 1
    assert cli.container["Id"] == "owned-id"
    assert not cli.removed


@pytest.mark.parametrize(("redirect_path", "endpoint"), [("/health", "health"), ("/", "identity")])
def test_redirect_is_not_followed_or_accepted(monkeypatch, redirect_path, endpoint):
    cli = FakeDocker()

    def get(url, *, timeout, allow_redirects):
        assert 0 < timeout <= 1
        if url.endswith(redirect_path) and not allow_redirects:
            return SimpleNamespace(status_code=302, content=b"")
        return SimpleNamespace(status_code=200, content=b'{"service_id":"voice","role":"backup"}')

    monkeypatch.setattr(requests, "get", get)
    with client_for(cli, request=probe) as client:
        result = client.post("/recover", json=INCIDENT).json()
    assert result["status"] == "failed"
    assert f"{endpoint} endpoint returned HTTP 302" in result["error"]
    assert cli.removed == ["owned-id"]
