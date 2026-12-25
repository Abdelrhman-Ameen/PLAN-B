import json
from concurrent.futures import ThreadPoolExecutor
from http.client import IncompleteRead
from subprocess import CompletedProcess
from threading import Barrier
from types import SimpleNamespace

import pytest
import requests
from fastapi.testclient import TestClient

from docker_worker.api import DEFAULT_INVENTORY, create_app, load_services
from docker_worker.runtime import DockerRuntime, Service, probe


INCIDENT = {"incident_id": "cfa506f7-3473-4131-9b59-8387a40860c6", "service_id": "voice"}
IMAGE = "planb/demo:v1"


class FakeDocker:
    def __init__(self):
        self.containers = {}
        self.image_exists = True
        self.port_conflict = False
        self.run_calls = 0
        self.removed = []

    def __call__(self, args, timeout):
        if args[:2] == ("container", "inspect"):
            container = self.containers.get(args[2])
            if container is None:
                return CompletedProcess(args, 1, "", "Error: No such container")
            return CompletedProcess(args, 0, json.dumps([container]), "")
        if args[:2] == ("image", "inspect"):
            assert args[2] == IMAGE
            return CompletedProcess(args, 0 if self.image_exists else 1, "[]", "No such image")
        if args[0] == "run":
            assert "--pull=never" in args
            name = args[args.index("--name") + 1]
            assert name not in self.containers
            cpu = int(args[args.index("--cpus") + 1])
            memory = int(args[args.index("--memory") + 1].removesuffix("m"))
            ip, port, target = args[args.index("--publish") + 1].split(":")
            assert target == "8080"
            labels = dict(args[i + 1].split("=", 1) for i, value in enumerate(args) if value == "--label")
            assert f"SERVICE_ID={labels['planb.service']}" in args
            assert "ROLE=backup" in args
            self.run_calls += 1
            self.containers[name] = {
                "Id": f"owned-{labels['planb.service']}",
                "Config": {"Labels": labels, "Image": args[-1]},
                "HostConfig": {"NanoCpus": cpu * 1_000_000_000, "Memory": memory * 1024 * 1024},
                "State": {"Running": not self.port_conflict},
                "NetworkSettings": {"Ports": {"8080/tcp": [{"HostIp": ip, "HostPort": port}]}},
            }
            if self.port_conflict:
                return CompletedProcess(args, 1, "", "Bind for 127.0.0.1:9101 failed: port is already allocated")
            return CompletedProcess(args, 0, self.containers[name]["Id"], "")
        assert args[:2] == ("container", "rm")
        name = next(name for name, container in self.containers.items() if container["Id"] == args[-1])
        self.removed.append(args[-1])
        del self.containers[name]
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
        assert cli.removed == ["owned-voice"]


def test_unhealthy_or_wrong_identity_never_returns_ready():
    for health, service_id in [(503, "voice"), (200, "internet")]:
        cli = FakeDocker()
        with client_for(cli, health, service_id) as client:
            result = client.post("/recover", json=INCIDENT).json()
        assert result["status"] == "failed"
        assert "did not become healthy" in result["error"]
        assert cli.removed == ["owned-voice"]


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
        assert cli.removed == ["owned-voice"]


def test_unmanaged_container_is_preserved_and_unknown_service_is_rejected():
    cli = FakeDocker()
    cli.containers["planb-voice-backup"] = {"Id": "unrelated-id", "Config": {"Labels": {}}, "State": {"Running": True}}
    with client_for(cli) as client:
        assert client.post("/recover", json=dict(INCIDENT, service_id="internet")).status_code == 404
        assert "unmanaged" in client.post("/recover", json=INCIDENT).json()["error"]
        assert client.post("/release", json=INCIDENT).status_code == 409
    assert cli.containers["planb-voice-backup"]["Id"] == "unrelated-id"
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
    assert cli.removed == ["owned-voice"]
    assert not cli.containers


@pytest.mark.parametrize(("field", "value"), [("NanoCpus", 500_000_000), ("Memory", 256 * 1024 * 1024)])
def test_existing_container_with_changed_resource_limits_is_rejected(field, value):
    cli = FakeDocker()
    with client_for(cli) as client:
        assert client.post("/recover", json=INCIDENT).json()["status"] == "ready"
        cli.containers["planb-voice-backup"]["HostConfig"][field] = value
        result = client.post("/recover", json=INCIDENT).json()
    assert result["status"] == "failed"
    assert "does not match configuration" in result["error"]
    assert cli.run_calls == 1
    assert cli.containers["planb-voice-backup"]["Id"] == "owned-voice"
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
    assert cli.removed == ["owned-voice"]


def test_all_services_use_distinct_guest_ports_and_host_urls(tmp_path):
    inventory = tmp_path / "services.yaml"
    inventory.write_text(
        DEFAULT_INVENTORY.read_text().replace("backup_port: 9103", "backup_port: 9103, guest_port: 19103")
    )
    services = load_services(inventory, "192.168.50.2")
    cli = FakeDocker()
    expected = {"voice": (9101, 512), "internet": (9102, 1024), "sms": (9103, 256), "ussd": (9104, 256)}
    assert set(services) == set(expected)
    probes = []

    def request(url, timeout):
        probes.append(url)
        port = int(url.split(":")[-1].split("/")[0])
        service_id = next(name for name, spec in services.items() if spec.published_port == port)
        return 200, json.dumps({"service_id": service_id, "role": "backup"}).encode()

    runtime = DockerRuntime(cli=cli, request=request, startup_timeout=1)
    with TestClient(create_app(services, runtime)) as client:
        for name, (port, memory) in expected.items():
            incident = dict(INCIDENT, service_id=name)
            result = client.post("/recover", json=incident).json()
            assert result["status"] == "ready"
            assert result["backup_url"] == f"http://127.0.0.1:{port}"
            guest_port = 19103 if name == "sms" else port
            base = f"http://192.168.50.2:{guest_port}"
            assert probes[-2:] == [base + "/health", base + "/"]
            container = cli.containers[f"planb-{name}-backup"]
            assert container["Config"]["Labels"]["planb.service"] == name
            assert container["HostConfig"]["NanoCpus"] == 1_000_000_000
            assert container["HostConfig"]["Memory"] == memory * 1024 * 1024
            assert container["NetworkSettings"]["Ports"]["8080/tcp"] == [
                {"HostIp": "192.168.50.2", "HostPort": str(guest_port)}
            ]
        assert client.post("/recover", json=dict(INCIDENT, service_id="heartbeat")).status_code == 404
        assert client.post("/release", json=dict(INCIDENT, service_id="sms")).status_code == 204
        assert set(cli.containers) == {"planb-voice-backup", "planb-internet-backup", "planb-ussd-backup"}


def test_different_services_start_concurrently_and_release_independently():
    cli = FakeDocker()
    services = load_services(DEFAULT_INVENTORY)
    started = Barrier(2)

    def request(url, timeout):
        if url.endswith("/health"):
            started.wait(timeout=2)
            return 200, b""
        name = "voice" if ":9101/" in url else "internet"
        return 200, json.dumps({"service_id": name, "role": "backup"}).encode()

    runtime = DockerRuntime(cli=cli, request=request, startup_timeout=4)
    internet = dict(INCIDENT, service_id="internet", incident_id="cfa506f7-3473-4131-9b59-8387a40860c7")
    with TestClient(create_app(services, runtime)) as client, ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(client.post, "/recover", json=incident) for incident in (INCIDENT, internet)]
        assert [future.result().json()["status"] for future in pending] == ["ready", "ready"]
        assert client.post("/release", json=INCIDENT).status_code == 204
        assert set(cli.containers) == {"planb-internet-backup"}
        assert client.post("/release", json=internet).status_code == 204
        assert not cli.containers


@pytest.mark.parametrize("replacement", ["backup_port: 9101", "backup_port: 9102, guest_port: 9101"])
def test_inventory_rejects_duplicate_ports(tmp_path, replacement):
    inventory = tmp_path / "services.yaml"
    inventory.write_text(DEFAULT_INVENTORY.read_text().replace("backup_port: 9102", replacement))
    with pytest.raises(ValueError, match="distinct host and guest ports"):
        load_services(inventory)


@pytest.mark.parametrize("replacement", [
    "backup_port: 8101",
    "backup_port: 9100",
    "backup_port: 9102, guest_port: 8101",
    "backup_port: 9102, guest_port: 9100",
])
def test_inventory_rejects_reserved_ports(tmp_path, replacement):
    inventory = tmp_path / "services.yaml"
    inventory.write_text(DEFAULT_INVENTORY.read_text().replace("backup_port: 9102", replacement))
    with pytest.raises(ValueError, match="reserved.*internet"):
        load_services(inventory)
