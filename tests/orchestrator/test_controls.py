import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from orchestrator.api import INVENTORY_PATH, create_app
from orchestrator.scheduler import Scheduler, load_inventory


class Lab:
    now = 0
    route_override = None
    primary_health = 200
    primary_role = "primary"
    release_status = 204
    recovery_gate = None
    release_gate = None

    def __init__(self):
        self.inventory = load_inventory(INVENTORY_PATH)
        self.scheduler = Scheduler(self.inventory, lambda: self.now)
        self.active = {}
        self.recoveries = []
        self.releases = []
        self.release_started = Event()
        self.voice = self.incident("voice")
        self.internet = self.incident("internet")

    def incident(self, service_id):
        payload = {"service_id": service_id, "incident_id": str(uuid4())}
        self.active[service_id] = payload
        return payload

    async def request(self, request):
        assert request.url.host == "127.0.0.1"
        path = request.url.path
        if path == "/recover":
            assert request.url.port == 8101
            payload = json.loads(request.content)
            self.recoveries.append(payload)
            await self.wait(self.recovery_gate)
            port = self.inventory.services[payload["service_id"]].backup_port
            return httpx.Response(200, json={
                "incident_id": payload["incident_id"], "status": "ready",
                "backup_url": f"http://127.0.0.1:{port}",
            })
        if path == "/release":
            assert request.url.port == 8101
            self.releases.append(json.loads(request.content))
            self.release_started.set()
            await self.wait(self.release_gate)
            return httpx.Response(self.release_status)
        if path.startswith("/routes/"):
            assert request.url.port == 8080
            service_id = path.rsplit("/", 1)[1]
            route = {**self.active[service_id], "verified": True, "role": "primary"}
            route.update(self.route_override or {})
            return httpx.Response(200, json=route)
        service_id = next(
            name for name, service in self.inventory.services.items() if service.primary_port == request.url.port
        )
        if path == "/health":
            return httpx.Response(self.primary_health)
        assert path == "/"
        return httpx.Response(200, json={"service_id": service_id, "role": self.primary_role})

    @staticmethod
    async def wait(gate):
        while gate is not None and not gate.is_set():
            await asyncio.sleep(0.01)


@pytest.fixture
def lab():
    fixture = Lab()
    app = create_app(
        fixture.inventory, scheduler=fixture.scheduler,
        worker_transport=httpx.MockTransport(fixture.request),
    )
    with TestClient(app) as client:
        fixture.client = client
        yield fixture


def budget(lab):
    return lab.client.get("/budget").json()


def state(lab, service_id, expected):
    deadline = monotonic() + 2
    while monotonic() < deadline:
        result = lab.client.get(f"/services/{service_id}").json()
        if result["status"] == expected:
            return result
        sleep(0.01)
    pytest.fail(f"{service_id} did not reach {expected}")


def submit(lab, *incidents):
    for payload in incidents:
        assert lab.client.post("/incidents", json=payload).status_code == 202


def test_budget_increase_dispatches_waiting_service_once(lab):
    submit(lab, lab.internet, lab.voice)
    assert [job["reason"] for job in budget(lab)["queue"]] == ["collecting_batch"] * 2
    lab.now = 5
    state(lab, "voice", "ready")
    before = budget(lab)
    assert before["available"] == {"cpu": 0, "ram_mib": 512}
    assert before["queue"] == [{
        **lab.internet, "priority": 2, "runtime": "docker", "status": "queued",
        "reason": "waiting_for_capacity",
    }]
    for invalid in ({"cpu": 0, "ram_mib": 1024}, {"cpu": 1, "ram_mib": 256},
                    {"cpu": 5, "ram_mib": 2048}, {"cpu": 2, "ram_mib": 2049}):
        assert lab.client.put("/budget", json=invalid).status_code == 409
        assert budget(lab) == before
    assert lab.client.put("/budget", json={"cpu": True, "ram_mib": 1024}).status_code == 422
    for _ in range(2):
        response = lab.client.put("/budget", json={"cpu": 2, "ram_mib": 2048})
        assert response.status_code == 200
        assert response.json()["queue"] == []
    state(lab, "internet", "ready")
    assert lab.recoveries == [lab.voice, lab.internet]
    assert budget(lab)["reserved"] == {"cpu": 2, "ram_mib": 1536}


def test_failed_cleanup_retains_reservation_and_retry_clears_it_once(lab):
    submit(lab, lab.voice, lab.internet)
    lab.now = 5
    state(lab, "voice", "ready")
    lab.release_status = 503
    assert lab.client.post("/reset/voice", json=lab.voice).status_code == 503
    assert "503" in state(lab, "voice", "ready")["error"]
    assert budget(lab)["reserved"] == {"cpu": 1, "ram_mib": 512}
    state(lab, "internet", "queued")
    lab.release_status = 204
    for _ in range(2):
        assert lab.client.post("/reset/voice", json=lab.voice).status_code == 204
    state(lab, "voice", "primary")
    state(lab, "internet", "ready")
    assert lab.releases == [lab.voice, lab.voice]
    assert budget(lab)["reserved"] == {"cpu": 1, "ram_mib": 1024}
    assert lab.client.post("/reset/internet", json=lab.internet).status_code == 204
    assert budget(lab)["reserved"] == {"cpu": 0, "ram_mib": 0}


@pytest.mark.parametrize("override", [
    {"verified": False}, {"verified": "true"}, {"role": "backup"},
    {"incident_id": str(uuid4())}, {"service_id": "sms"},
])
def test_unverified_route_does_not_release(lab, override):
    submit(lab, lab.voice)
    lab.now = 5
    state(lab, "voice", "ready")
    lab.route_override = override
    assert lab.client.post("/reset/voice", json=lab.voice).status_code == 409
    assert lab.releases == []
    assert budget(lab)["reserved"] == {"cpu": 1, "ram_mib": 512}


def test_stale_reset_and_unhealthy_primary_do_not_release(lab):
    submit(lab, lab.voice)
    lab.now = 5
    state(lab, "voice", "ready")
    stale = dict(lab.voice, incident_id=str(uuid4()))
    assert lab.client.post("/reset/voice", json=stale).status_code == 409
    assert lab.client.post("/reset/internet", json=lab.voice).status_code == 409
    lab.primary_health = 302
    assert lab.client.post("/reset/voice", json=lab.voice).status_code == 503
    lab.primary_health = 200
    lab.primary_role = "backup"
    assert lab.client.post("/reset/voice", json=lab.voice).status_code == 503
    assert lab.releases == []


def test_queued_reset_cancels_without_starting_or_releasing(lab):
    submit(lab, lab.voice)
    assert lab.client.post("/reset/voice", json=lab.voice).status_code == 204
    lab.now = 5
    assert lab.client.post("/incidents", json=lab.voice).status_code == 202
    assert budget(lab)["queue"] == []
    assert lab.releases == lab.recoveries == []
    state(lab, "voice", "primary")
    new_voice = lab.incident("voice")
    submit(lab, new_voice)
    lab.now = 10
    state(lab, "voice", "ready")
    assert lab.client.post("/reset/voice", json=lab.voice).status_code == 204
    assert lab.releases == []
    assert budget(lab)["reserved"] == {"cpu": 1, "ram_mib": 512}


def test_starting_cannot_be_reset(lab):
    lab.recovery_gate = Event()
    submit(lab, lab.voice)
    lab.now = 5
    state(lab, "voice", "starting")
    assert lab.client.post("/reset/voice", json=lab.voice).status_code == 409
    assert lab.releases == []
    lab.recovery_gate.set()
    state(lab, "voice", "ready")


def test_concurrent_resets_send_one_release(lab):
    submit(lab, lab.voice)
    lab.now = 5
    state(lab, "voice", "ready")
    lab.release_gate = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(lab.client.post, "/reset/voice", json=lab.voice)
        try:
            assert lab.release_started.wait(timeout=2)
            assert lab.client.post("/reset/voice", json=lab.voice).status_code == 409
            assert budget(lab)["reserved"] == {"cpu": 1, "ram_mib": 512}
        finally:
            lab.release_gate.set()
        assert first.result(timeout=2).status_code == 204
    assert lab.client.post("/reset/voice", json=lab.voice).status_code == 204
    assert lab.releases == [lab.voice]
    assert budget(lab)["reserved"] == {"cpu": 0, "ram_mib": 0}
