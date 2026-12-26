"""Test confirmed failback and parallel dashboard reads without stopping live services."""
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

from dashboard.api import create_app
from dashboard.backend import BackendActionError, FixtureBackend, LiveBackend
from qemu_lab import deploy, services


def test_return_requires_confirmation_and_restores_only_selected_service():
    with TestClient(create_app(FixtureBackend())) as client:
        for name in ("internet", "voice"):
            client.post("/api/stop/" + name, json={"confirmed": True})
        status = client.get("/api/status").json()
        voice, internet = status["services"][:2]
        assert internet["status"] == "queued"
        body = {"incident_id": internet["incident_id"], "confirmed": False}
        assert client.post("/api/return/internet", json=body).status_code == 400
        body["confirmed"] = True
        assert client.post("/api/return/other", json=body).status_code == 404
        assert client.post("/api/return/internet", json=body).status_code == 202
        status = client.get("/api/status").json()
        assert status["services"][1]["status"] == "primary"
        assert status["services"][0]["incident_id"] == voice["incident_id"]
        assert status["services"][0]["route_role"] == "backup"
        assert status["budget"]["queue"] == []
        assert status["budget"]["reserved"]["cpu"] == 1
        body["incident_id"] = voice["incident_id"]
        assert client.post("/api/return/voice", json=body).status_code == 202
        status = client.get("/api/status").json()
        assert status["services"][0]["return_action"]["state"] == "done"
        assert status["budget"]["reserved"] == {"cpu": 0, "ram_mib": 0}


@pytest.mark.parametrize("outcome", ["normal", "lost_reply", "changed", "unhealthy", "backup_remains"])
def test_verified_return(monkeypatch, outcome):
    calls = []
    checks = 0
    cleared = False
    def handler(req):
        nonlocal checks, cleared
        base = dict(service_id="sms", incident_id=None if cleared else "original")
        if req.method == "POST":
            assert req.url.path == "/rearm/sms" and checks == 5
            calls.append("rearm")
            cleared = True
            if outcome == "lost_reply":
                raise httpx.ReadTimeout("lost reply")
            return httpx.Response(200, json={"role": "primary"})
        if req.url.port == 8000:
            return httpx.Response(200, json={**base, "status": "primary" if cleared else "ready"})
        if req.url.port == 8001:
            if calls and not cleared:
                if outcome == "changed":
                    base["incident_id"] = "new"
                if outcome != "unhealthy":
                    checks += 1
            return httpx.Response(200, json={**base, "return_eligible": checks >= 5,
                                             "return_healthy_streak": checks})
        assert req.url.path in ("/app/sms", "/routes/sms")
        return httpx.Response(200, json={**base, "role": "primary", "verified": True})

    class Clock:
        now = 0
        def sleep(self, seconds):
            self.now += seconds
        def monotonic(self):
            return self.now

    monkeypatch.setattr("dashboard.backend.time", Clock())
    monkeypatch.setattr(deploy, "start_primaries", lambda name: calls.append(name))
    monkeypatch.setattr(services, "serves", lambda name, role: role == "backup" and outcome == "backup_remains")
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        backend = LiveBackend(http_client=http)
        if outcome in ("changed", "unhealthy", "backup_remains"):
            with pytest.raises(BackendActionError):
                backend.restore("sms", "original", lambda msg: None)
        else:
            backend.restore("sms", "original", lambda msg: None)
        assert calls == (["sms"] if outcome in ("changed", "unhealthy") else ["sms", "rearm"])
        backend.close()


def test_status_reads_run_concurrently():
    barrier = threading.Barrier(10, timeout=4)
    def handler(req):
        barrier.wait()
        return httpx.Response(200, json=[] if req.url.path == "/alerts" else {})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        with TestClient(create_app(LiveBackend(http_client=http))) as client:
            assert client.get("/api/status").json()["errors"] == []


@pytest.mark.parametrize("first_action", ["stop", "return"])
def test_actions_exclude_each_other_only_for_the_same_service(first_action, monkeypatch):
    backend = FixtureBackend()
    started = threading.Event()
    release = threading.Event()
    method = "stop_primary" if first_action == "stop" else "restore"
    original = getattr(backend, method)
    payload = {"confirmed": True}
    if first_action == "return":
        backend.stop_primary("voice")
        payload["incident_id"] = backend.snapshot()["services"][0]["incident_id"]

    def paused(name, *args):
        if name == "voice":
            started.set()
            assert release.wait(10)
        return original(name, *args)

    monkeypatch.setattr(backend, method, paused)
    with TestClient(create_app(backend)) as client, ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, f"/api/{first_action}/voice", json=payload)
        try:
            assert started.wait(5)
            assert client.post("/api/stop/voice", json={"confirmed": True}).status_code == 409
            repeat = {"confirmed": True, "incident_id": "stale"}
            assert client.post("/api/return/voice", json=repeat).status_code == 409
            assert client.post("/api/stop/sms", json={"confirmed": True}).status_code == 200
            assert client.get("/api/status").status_code == 200
        finally:
            release.set()
        assert first.result().status_code == (200 if first_action == "stop" else 202)
        assert client.post("/api/stop/voice", json={"confirmed": True}).status_code == 200
