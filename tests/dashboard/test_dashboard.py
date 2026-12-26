"""Deterministic tests for the Ramses Operations Dashboard (Issue #21)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dashboard.api import create_app
from dashboard.backend import (
    ALLOWLISTED_SERVICES,
    FixtureBackend,
    LiveBackend,
    LiveBackendConfig,
)


class FakeControlMonitorGatewayAndFaultBackend:
    """Starts tiny local HTTP servers simulating Control, Monitor, Gateway, and Fault Adapter."""

    def __init__(self) -> None:
        self.stop_calls: list[str] = []
        self.fault_status_override: int | None = None
        self.alerts: list[dict[str, Any]] = [
            {
                "code": "BACKUP_HEARTBEAT_LOST",
                "site_id": "backup",
                "service_id": None,
                "observed_at": "2026-12-26T12:00:00Z",
            }
        ]
        self.controller_services: dict[str, dict[str, Any]] = {
            name: {
                "service_id": name,
                "incident_id": None,
                "status": "primary",
                "backup_url": None,
                "error": None,
            }
            for name in ALLOWLISTED_SERVICES
        }
        self.budget: dict[str, Any] = {
            "total": {"cpu": 1, "ram_mib": 1024},
            "reserved": {"cpu": 0, "ram_mib": 0},
            "available": {"cpu": 1, "ram_mib": 1024},
            "queue": [],
        }
        self.routes: dict[str, dict[str, Any]] = {
            name: {
                "service_id": name,
                "incident_id": None,
                "role": "primary",
                "verified": True,
                "target_url": f"http://127.0.0.1:900{i}",
            }
            for i, name in enumerate(ALLOWLISTED_SERVICES, start=1)
        }
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/budget":
                    self._reply_json(200, fake.budget)
                elif self.path == "/alerts":
                    self._reply_json(200, fake.alerts)
                elif self.path.startswith("/services/"):
                    svc = self.path.removeprefix("/services/")
                    if svc in fake.controller_services:
                        self._reply_json(200, fake.controller_services[svc])
                    else:
                        self._reply_json(404, {"detail": "unknown service"})
                elif self.path.startswith("/routes/"):
                    svc = self.path.removeprefix("/routes/")
                    if svc in fake.routes:
                        self._reply_json(200, fake.routes[svc])
                    else:
                        self._reply_json(404, {"detail": "unknown route"})
                else:
                    self._reply_json(404, {"detail": "not found"})

            def do_POST(self) -> None:
                if not self.path.startswith("/lab/stop/"):
                    self._reply_json(404, {"detail": "not found"})
                    return
                svc = self.path.removeprefix("/lab/stop/")
                fake.stop_calls.append(svc)
                if fake.fault_status_override is not None:
                    self._reply_json(
                        fake.fault_status_override,
                        {"detail": "Docker could not stop or verify the primary"},
                    )
                    return
                if svc not in fake.controller_services:
                    self._reply_json(404, {"detail": "Unknown Ramses primary"})
                    return
                fake.controller_services[svc]["status"] = "queued"
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _reply_json(self, code: int, body: Any) -> None:
                data = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


@pytest.fixture
def live_servers() -> FakeControlMonitorGatewayAndFaultBackend:
    servers = FakeControlMonitorGatewayAndFaultBackend()
    try:
        yield servers
    finally:
        servers.stop()


def test_fixture_mode_shows_all_four_services_and_targets_only_selected_primary() -> None:
    backend = FixtureBackend()
    client = TestClient(create_app(backend))

    # Dashboard HTML loads with Confirm/Cancel modal and all 4 service references.
    html = client.get("/")
    assert html.status_code == 200
    assert "Confirm Primary Stop" in html.text
    assert "modal-cancel-btn" in html.text
    assert "modal-confirm-btn" in html.text

    # Initial status shows all four services on primary.
    status = client.get("/api/status").json()
    assert status["mode"] == "fixture"
    assert [s["service_id"] for s in status["services"]] == ["voice", "internet", "sms", "ussd"]
    assert all(s["status"] == "primary" for s in status["services"])
    assert status["budget"]["reserved"] == {"cpu": 0, "ram_mib": 0}

    # Unconfirmed stop (Cancel / missing confirmation) MUST be rejected and change nothing.
    unconfirmed = client.post("/api/stop/voice", json={"confirmed": False})
    assert unconfirmed.status_code == 400
    after_cancel = client.get("/api/status").json()
    assert all(s["status"] == "primary" for s in after_cancel["services"])

    # Confirmed stop targets ONLY voice; internet, sms, ussd stay primary!
    stopped = client.post("/api/stop/voice", json={"confirmed": True})
    assert stopped.status_code == 200
    assert stopped.json()["service_id"] == "voice"

    # Refreshing transitions voice through starting -> ready (backup) with reservations updated.
    snap1 = client.get("/api/status").json()
    by_id_1 = {s["service_id"]: s for s in snap1["services"]}
    assert by_id_1["voice"]["status"] == "starting"
    for other in ("internet", "sms", "ussd"):
        assert by_id_1[other]["status"] == "primary"

    snap2 = client.get("/api/status").json()
    by_id_2 = {s["service_id"]: s for s in snap2["services"]}
    assert by_id_2["voice"]["status"] == "ready"
    assert by_id_2["voice"]["route_role"] == "backup"
    assert by_id_2["voice"]["route_verified"] is True
    assert snap2["budget"]["reserved"] == {"cpu": 1, "ram_mib": 512}


def test_fixture_mode_reports_backend_error_and_rejects_unknown_service() -> None:
    backend = FixtureBackend()
    backend.simulate_stop_error = "Docker could not stop or verify the primary"
    client = TestClient(create_app(backend))

    # Unknown service returns 404.
    assert client.post("/api/stop/unknown", json={"confirmed": True}).status_code == 404

    # Backend error is surfaced clearly with 503.
    err = client.post("/api/stop/voice", json={"confirmed": True})
    assert err.status_code == 503
    assert "Docker could not stop" in err.json()["detail"]


def test_live_mode_reads_control_monitor_gateway_and_sends_confirmed_stop(
    live_servers: FakeControlMonitorGatewayAndFaultBackend,
) -> None:
    backend = LiveBackend(
        LiveBackendConfig(
            controller_url=live_servers.url,
            monitor_url=live_servers.url,
            gateway_url=live_servers.url,
            fault_adapter_url=live_servers.url,
        )
    )
    client = TestClient(create_app(backend))

    snap = client.get("/api/status").json()
    assert snap["mode"] == "live"
    assert snap["errors"] == []
    assert [s["service_id"] for s in snap["services"]] == ["voice", "internet", "sms", "ussd"]
    assert snap["alerts"][0]["code"] == "BACKUP_HEARTBEAT_LOST"
    assert snap["budget"]["total"] == {"cpu": 1, "ram_mib": 1024}

    # Unconfirmed stop sends ZERO requests to the fault adapter!
    assert client.post("/api/stop/internet", json={"confirmed": False}).status_code == 400
    assert live_servers.stop_calls == []

    # Confirmed stop hits ONLY /lab/stop/internet and updates status on refresh.
    ok = client.post("/api/stop/internet", json={"confirmed": True})
    assert ok.status_code == 200
    assert live_servers.stop_calls == ["internet"]

    updated = client.get("/api/status").json()
    by_id = {s["service_id"]: s for s in updated["services"]}
    assert by_id["internet"]["status"] == "queued"
    for other in ("voice", "sms", "ussd"):
        assert by_id[other]["status"] == "primary"


def test_live_mode_surfaces_fault_adapter_and_unreachable_backend_failures(
    live_servers: FakeControlMonitorGatewayAndFaultBackend,
) -> None:
    backend = LiveBackend(
        LiveBackendConfig(
            controller_url=live_servers.url,
            monitor_url=live_servers.url,
            gateway_url=live_servers.url,
            fault_adapter_url=live_servers.url,
            read_timeout_seconds=0.3,
            stop_timeout_seconds=0.3,
        )
    )
    client = TestClient(create_app(backend))

    # 1. Fault adapter returns 503 -> Dashboard reports the error clearly.
    live_servers.fault_status_override = 503
    fail = client.post("/api/stop/voice", json={"confirmed": True})
    assert fail.status_code == 503
    assert "Docker could not stop" in fail.json()["detail"]

    # 2. All backends stop -> Dashboard still loads /api/status cleanly with error messages.
    live_servers.stop()
    degraded = client.get("/api/status")
    assert degraded.status_code == 200
    body = degraded.json()
    assert len(body["errors"]) > 0
    assert [s["service_id"] for s in body["services"]] == ["voice", "internet", "sms", "ussd"]
