import asyncio
from dataclasses import replace
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from orchestrator.api import INVENTORY_PATH, create_app
from orchestrator.fake_worker import create_fake_worker
from orchestrator.scheduler import Capacity, Scheduler, load_inventory


@pytest.fixture
def inventory():
    return replace(load_inventory(INVENTORY_PATH), budget=Capacity(4, 2048))


class Clock:
    now = 0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


def incident(service_id="voice"):
    return {"incident_id": str(uuid4()), "service_id": service_id}


def wait_for_state(client, service_id, status):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        response = client.get(f"/services/{service_id}")
        assert response.status_code == 200
        state = response.json()
        if state["status"] == status:
            return state
        sleep(0.01)
    pytest.fail(f"{service_id} did not reach {status}. Last state: {state}")


def test_acknowledgement_and_status_remain_responsive(inventory, clock):
    started, release = Event(), Event()
    calls = []
    payload = incident()

    async def slow_worker(request):
        calls.append(request)
        started.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        return httpx.Response(200, json={
            "incident_id": payload["incident_id"],
            "status": "ready",
            "backup_url": "http://127.0.0.1:9101",
        })

    scheduler = Scheduler(inventory, clock)
    app = create_app(inventory, scheduler=scheduler, worker_transport=httpx.MockTransport(slow_worker))
    with TestClient(app) as client:
        try:
            assert client.post("/incidents", json=payload).status_code == 202
            assert client.get("/services/voice").json()["status"] == "queued"
            assert not started.is_set()
            clock.now = 5
            assert started.wait(timeout=2)
            assert client.get("/services/voice").json()["status"] == "starting"
            assert client.get("/services/internet").json()["status"] == "primary"
            assert client.post("/incidents", json=payload).status_code == 202
        finally:
            release.set()
        ready = wait_for_state(client, "voice", "ready")
        assert ready["backup_url"] == "http://127.0.0.1:9101"
        assert ready["incident_id"] == payload["incident_id"]
        assert ready["queued_at"] <= ready["started_at"] <= ready["finished_at"]
        assert ready["error"] is None
        assert len(calls) == 1


def test_all_services_use_same_worker_and_expected_urls(inventory, clock):
    fake = create_fake_worker(inventory, delay_seconds=0)
    transport = httpx.ASGITransport(app=fake)
    calls = []

    async def capture(request):
        calls.append(str(request.url))
        response = await transport.handle_async_request(request)
        await response.aread()
        return response

    app = create_app(inventory, scheduler=Scheduler(inventory, clock), worker_transport=httpx.MockTransport(capture))
    with TestClient(app) as client:
        for service_id in inventory.services:
            assert client.post("/incidents", json=incident(service_id)).status_code == 202
        clock.now = 5
        for service_id, spec in inventory.services.items():
            ready = wait_for_state(client, service_id, "ready")
            assert ready["backup_url"] == f"http://127.0.0.1:{spec.backup_port}"
    assert calls == [inventory.worker_url + "/recover"] * 4


def test_invalid_ids_and_conflicting_incidents(inventory, clock):
    app = create_app(inventory, scheduler=Scheduler(inventory, clock))
    with TestClient(app) as client:
        assert client.post("/incidents", json=incident("heartbeat")).status_code == 404
        assert client.get("/services/heartbeat").status_code == 404
        assert client.post("/incidents", json={"incident_id": "bad", "service_id": "voice"}).status_code == 422
        payload = incident()
        assert client.post("/incidents", json=payload).status_code == 202
        assert client.post("/incidents", json=dict(payload, service_id="sms")).status_code == 409
        assert client.post("/incidents", json=incident()).status_code == 409
        assert client.post("/incidents", json=payload).status_code == 202


@pytest.mark.parametrize("scenario", [
    "redirect", "wrong_id", "wrong_url", "worker_failed", "invalid_json", "unavailable", "timeout",
])
def test_unverified_worker_result_retains_reservation(inventory, clock, scenario):
    payload = incident()
    calls = []

    async def worker(request):
        calls.append(str(request.url))
        result = {
            "incident_id": payload["incident_id"],
            "backup_url": "http://127.0.0.1:9101",
            "status": "ready",
        }
        if scenario == "timeout":
            await asyncio.sleep(10)
        if scenario == "redirect":
            return httpx.Response(307, headers={"Location": "/elsewhere"})
        if scenario == "wrong_id":
            result["incident_id"] = str(uuid4())
        if scenario == "wrong_url":
            result["backup_url"] = "http://127.0.0.1:9102"
        if scenario == "worker_failed":
            result["status"] = "failed"
        if scenario == "invalid_json":
            return httpx.Response(200, text="not JSON")
        if scenario == "unavailable":
            return httpx.Response(503)
        return httpx.Response(200, json=result)

    scheduler = Scheduler(inventory, clock)
    app = create_app(
        inventory, scheduler=scheduler, worker_transport=httpx.MockTransport(worker), worker_timeout=0.2,
    )
    with TestClient(app) as client:
        assert client.post("/incidents", json=payload).status_code == 202
        clock.now = 5
        failed = wait_for_state(client, "voice", "failed")
        assert failed["backup_url"] is None
        assert failed["error"]
        assert failed["finished_at"] is not None
        assert scheduler.snapshot().reserved == Capacity(1, 512)
        assert client.get("/services/internet").json()["status"] == "primary"
        assert client.post("/incidents", json=payload).status_code == 202
    assert calls == [inventory.worker_url + "/recover"]
