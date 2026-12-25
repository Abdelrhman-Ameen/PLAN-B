"""Controller fault drills without a VM, Docker daemon or real-time batch waits."""

import json
from collections import Counter
from dataclasses import replace
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from orchestrator.api import INVENTORY_PATH, create_app
from orchestrator.scheduler import Capacity, Scheduler, load_inventory


class FaultLab:
    def __init__(self):
        self.inventory = replace(load_inventory(INVENTORY_PATH), budget=Capacity(2, 2048))
        self.now = 0
        self.allocations = {}
        self.recover_calls = Counter()
        self.release_calls = Counter()
        self.removals = Counter()
        self.recover_faults = {}
        self.release_faults = {}
        self.routes = {}

    def controller(self):
        scheduler = Scheduler(self.inventory, lambda: self.now)
        return create_app(
            self.inventory, scheduler=scheduler, worker_transport=httpx.MockTransport(self.request),
        )

    def incident(self, service_id):
        return {"service_id": service_id, "incident_id": str(uuid4())}

    def request(self, request):
        assert request.url.host == "127.0.0.1"
        if request.url.port == 8101:
            payload = json.loads(request.content)
            if request.url.path == "/recover":
                return self.recover(request, **payload)
            assert request.url.path == "/release"
            return self.release(request, **payload)
        if request.url.port == 8080:
            service_id = request.url.path.split("/")[-1]
            return httpx.Response(200, json=self.routes[service_id])
        service_id = next(
            name for name, spec in self.inventory.services.items() if spec.primary_port == request.url.port
        )
        assert request.url.path in ("/", "/health")
        return httpx.Response(200, json={"service_id": service_id, "role": "primary"})

    def recover(self, request, service_id, incident_id):
        self.recover_calls[service_id] += 1
        fault = self.recover_faults.get(service_id)
        if fault == "unavailable":
            return httpx.Response(503)
        if fault == "non_json":
            return httpx.Response(200, text="not JSON")
        if fault == "wrong_shape":
            return httpx.Response(200, json=["ready"])

        previous = self.allocations.setdefault(service_id, incident_id)
        if previous != incident_id:
            return httpx.Response(409)
        if fault == "lost_response":
            raise httpx.ReadTimeout("Recovery reply lost after allocation", request=request)
        port = self.inventory.services[service_id].backup_port
        return httpx.Response(200, json={
            "incident_id": "different-incident" if fault == "wrong_id" else incident_id,
            "status": "ready",
            "backup_url": f"http://127.0.0.1:{port if fault != 'wrong_url' else 9999}",
        })

    def release(self, request, service_id, incident_id):
        self.release_calls[service_id] += 1
        fault = self.release_faults.get(service_id)
        if fault == "unavailable":
            return httpx.Response(503)
        if service_id in self.allocations:
            if self.allocations[service_id] != incident_id:
                return httpx.Response(409)
            del self.allocations[service_id]
            self.removals[service_id] += 1
        if fault == "lost_response":
            raise httpx.ReadTimeout("Release reply lost after removal", request=request)
        return httpx.Response(204)


def submit(client, *incidents):
    for incident in incidents:
        assert client.post("/incidents", json=incident).status_code == 202


def wait_state(client, service_id, expected):
    deadline = monotonic() + 3
    state = None
    while monotonic() < deadline:
        response = client.get(f"/services/{service_id}")
        assert response.status_code == 200
        state = response.json()
        if state["status"] == expected:
            return state
        sleep(0.01)
    pytest.fail(f"{service_id} did not reach {expected}: {state}")


def reserved(client):
    return client.get("/budget").json()["reserved"]


def test_lost_recovery_and_release_replies_do_not_free_capacity_early():
    lab = FaultLab()
    voice, internet, sms = (lab.incident(name) for name in ("voice", "internet", "sms"))
    lab.recover_faults["internet"] = "lost_response"
    lab.routes["internet"] = {**internet, "role": "backup", "verified": True}

    with TestClient(lab.controller()) as client:
        submit(client, voice, internet, sms)
        lab.now = 5
        healthy_voice = wait_state(client, "voice", "ready")
        failed_internet = wait_state(client, "internet", "failed")
        assert failed_internet["backup_url"] is None
        assert "timed out" in failed_internet["error"]
        assert lab.allocations["internet"] == internet["incident_id"]
        assert reserved(client) == {"cpu": 2, "ram_mib": 1536}
        assert client.get("/services/sms").json()["status"] == "queued"

        submit(client, internet)
        assert client.post("/incidents", json=lab.incident("internet")).status_code == 409
        assert client.post("/incidents", json={**internet, "service_id": "ussd"}).status_code == 409
        assert lab.recover_calls["internet"] == 1
        assert client.post("/reset/internet", json=internet).status_code == 409
        assert not lab.release_calls

        lab.routes["internet"]["role"] = "primary"
        for failure in ("unavailable", "lost_response"):
            lab.release_faults["internet"] = failure
            assert client.post("/reset/internet", json=internet).status_code == 503
            assert reserved(client) == {"cpu": 2, "ram_mib": 1536}
            assert client.get("/services/sms").json()["status"] == "queued"
            assert client.get("/services/voice").json() == healthy_voice
        assert "internet" not in lab.allocations
        assert lab.removals["internet"] == 1

        del lab.release_faults["internet"]
        for _ in range(2):
            assert client.post("/reset/internet", json=internet).status_code == 204
        assert lab.release_calls["internet"] == 3
        assert lab.removals["internet"] == 1
        assert client.get("/services/internet").json()["status"] == "primary"
        wait_state(client, "sms", "ready")
        assert lab.recover_calls == {"voice": 1, "internet": 1, "sms": 1}
        assert reserved(client) == {"cpu": 2, "ram_mib": 768}
        assert client.get("/services/voice").json() == healthy_voice


@pytest.mark.parametrize("fault", ["non_json", "wrong_shape", "wrong_id", "wrong_url", "unavailable"])
def test_invalid_worker_reply_never_publishes_a_backup_or_displaces_healthy_voice(fault):
    lab = FaultLab()
    lab.recover_faults["internet"] = fault
    with TestClient(lab.controller()) as client:
        submit(client, lab.incident("voice"), lab.incident("internet"))
        lab.now = 5
        failed = wait_state(client, "internet", "failed")
        assert failed["backup_url"] is None
        assert failed["error"]
        assert wait_state(client, "voice", "ready")["backup_url"] == "http://127.0.0.1:9101"
        assert reserved(client) == {"cpu": 2, "ram_mib": 1536}


def test_invalid_endpoint_and_port_collision_are_rejected_before_dispatch(tmp_path):
    config = INVENTORY_PATH.read_text(encoding="utf-8")
    for original, invalid, field in (
        ("backup_port: 9101", "backup_port: 8101", "services.voice.backup_port"),
        ("http://127.0.0.1:8101", "http://127.0.0.1:8101/other", "worker_url"),
    ):
        path = tmp_path / "services.yaml"
        path.write_text(config.replace(original, invalid), encoding="utf-8")
        with pytest.raises(ValueError, match=field):
            load_inventory(path)


def test_restart_forgets_controller_state_but_worker_still_owns_backup():
    lab = FaultLab()
    voice = lab.incident("voice")
    with TestClient(lab.controller()) as client:
        submit(client, voice)
        lab.now = 5
        wait_state(client, "voice", "ready")
        assert reserved(client) == {"cpu": 1, "ram_mib": 512}

    with TestClient(lab.controller()) as restarted:
        assert reserved(restarted) == {"cpu": 0, "ram_mib": 0}
        assert restarted.get("/services/voice").json()["incident_id"] is None
        assert lab.allocations == {"voice": voice["incident_id"]}
        assert lab.release_calls == {}
