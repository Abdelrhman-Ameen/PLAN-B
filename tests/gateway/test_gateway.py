"""Deterministic tests for Gateway routing, verification, and safe failback (Issue #9)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from gateway.api import create_app
from gateway.router import (
    DEFAULT_GATEWAY_PORT,
    DEFAULT_RESET_TIMEOUT_SECONDS,
    GatewayConfig,
    GatewayRouter,
    ServiceRouteTarget,
)


class FakeServiceServer:
    """Local HTTP stand-in for one primary or backup service (/ and /health)."""

    def __init__(self, service_id: str, role: str) -> None:
        self.status_code: int = 200
        self.body: dict[str, Any] = {"service_id": service_id, "role": role}
        self.redirect_location: str | None = None
        self.before_reply_hook: Callable[[str], None] | None = None
        ep = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path not in ("/", "/health"):
                    self._reply(404, {"error": "not found"})
                    return
                if ep.before_reply_hook is not None:
                    ep.before_reply_hook(self.path)
                if ep.redirect_location is not None:
                    self.send_response(302)
                    self.send_header("Location", ep.redirect_location)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._reply(ep.status_code, ep.body)

            def _reply(self, code: int, body: dict[str, Any]) -> None:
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
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._thread.start()

    def set_ok(self, service_id: str, role: str) -> None:
        self.status_code = 200
        self.body = {"service_id": service_id, "role": role}
        self.redirect_location = None

    def set_unavailable(self) -> None:
        self.status_code = 503
        self.body = {"error": "simulated outage"}
        self.redirect_location = None

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


class FakeMonitorServer:
    """Local HTTP fake serving GET /services/{service_id} with return_eligible status."""

    def __init__(self) -> None:
        self.services: dict[str, dict[str, Any]] = {
            name: {
                "service_id": name,
                "incident_id": None,
                "accepted": False,
                "return_healthy_streak": 0,
                "return_eligible": False,
            }
            for name in ("voice", "internet", "sms", "ussd")
        }
        mon = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path.startswith("/services/"):
                    service_id = self.path.removeprefix("/services/")
                    info = mon.services.get(service_id)
                    if info is None:
                        self._reply(404, {"error": "unknown"})
                        return
                    self._reply(200, info)
                    return
                self._reply(404, {"error": "not found"})

            def _reply(self, code: int, body: dict[str, Any]) -> None:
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


class FakeControllerServer:
    """Local HTTP fake serving GET /services/{id} and POST /reset/{id}."""

    def __init__(self) -> None:
        self.services: dict[str, dict[str, Any]] = {
            name: {
                "service_id": name,
                "incident_id": None,
                "status": "primary",
                "backup_url": None,
                "error": None,
            }
            for name in ("voice", "internet", "sms", "ussd")
        }
        self.reset_requests: list[dict[str, Any]] = []
        self.reset_status_override: int | None = None
        self.reset_hook: Callable[[str], None] | None = None
        self.route_verifier: Callable[[str], dict[str, Any]] | None = None
        ctrl = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path.startswith("/services/"):
                    service_id = self.path.removeprefix("/services/")
                    info = ctrl.services.get(service_id)
                    if info is None:
                        self._reply(404, {"error": "unknown"})
                        return
                    self._reply(200, info)
                    return
                self._reply(404, {"error": "not found"})

            def do_POST(self) -> None:
                if not self.path.startswith("/reset/"):
                    self._reply(404, {"error": "not found"})
                    return
                service_id = self.path.removeprefix("/reset/")
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                ctrl.reset_requests.append({"service_id": service_id, "payload": payload})

                if ctrl.reset_hook is not None:
                    ctrl.reset_hook(service_id)

                if ctrl.reset_status_override is not None:
                    self._reply(ctrl.reset_status_override, {"error": "simulated reset failure"})
                    return

                # Mirror orchestrator/controls.py: verify Gateway's route is primary + verified
                # with the matching incident_id before releasing the backup.
                if ctrl.route_verifier is not None:
                    route = ctrl.route_verifier(service_id)
                    if (
                        route.get("service_id") != service_id
                        or route.get("incident_id") != payload.get("incident_id")
                        or route.get("role") != "primary"
                        or route.get("verified") is not True
                    ):
                        self._reply(409, {"error": "gateway route not verified primary"})
                        return

                ctrl.services[service_id] = {
                    "service_id": service_id,
                    "incident_id": None,
                    "status": "primary",
                    "backup_url": None,
                    "error": None,
                }
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _reply(self, code: int, body: dict[str, Any]) -> None:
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


class GatewayTestEnv:
    def __init__(self) -> None:
        self.primaries = {
            name: FakeServiceServer(name, "primary")
            for name in ("voice", "internet", "sms", "ussd")
        }
        self.backups = {
            name: FakeServiceServer(name, "backup")
            for name in ("voice", "internet", "sms", "ussd")
        }
        self.monitor = FakeMonitorServer()
        self.controller = FakeControllerServer()

        config = GatewayConfig(
            services=tuple(
                ServiceRouteTarget(
                    service_id=name,
                    primary_url=self.primaries[name].url,
                    backup_url=self.backups[name].url,
                )
                for name in ("voice", "internet", "sms", "ussd")
            ),
            controller_url=self.controller.url,
            monitor_url=self.monitor.url,
        )
        self.router = GatewayRouter(config)
        self.app = create_app(self.router, run_background_loop=False)
        self.client = TestClient(self.app)
        self.controller.route_verifier = lambda svc: self.router.route_state(svc).to_dict()

    def stop_all(self) -> None:
        for ep in self.primaries.values():
            ep.stop()
        for ep in self.backups.values():
            ep.stop()
        self.monitor.stop()
        self.controller.stop()


@pytest.fixture
def env() -> GatewayTestEnv:
    test_env = GatewayTestEnv()
    try:
        yield test_env
    finally:
        test_env.stop_all()


def test_primary_routing_and_503_when_neither_route_usable(env: GatewayTestEnv) -> None:
    assert DEFAULT_GATEWAY_PORT == 8080

    # Normal day: GET /app/voice serves from Ramses primary.
    resp = env.client.get("/app/voice")
    assert resp.status_code == 200
    assert resp.json() == {"service_id": "voice", "role": "primary"}

    # Primary fails with no backup ready -> HTTP 503 for voice, internet still 200.
    env.primaries["voice"].set_unavailable()
    assert env.client.get("/app/voice").status_code == 503
    assert env.client.get("/app/internet").status_code == 200

    # Unknown services return 404.
    assert env.client.get("/app/unknown").status_code == 404
    assert env.client.get("/routes/unknown").status_code == 404
    assert env.client.post("/rearm/unknown").status_code == 404


def test_verified_backup_serves_same_client_url_and_switches_each_service_separately(
    env: GatewayTestEnv,
) -> None:
    incident_id = str(uuid4())
    env.primaries["voice"].set_unavailable()
    env.controller.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "status": "ready",
        "backup_url": env.backups["voice"].url,
        "error": None,
    }

    env.router.sync_all()

    # Exact same client URL /app/voice now serves verified backup!
    resp = env.client.get("/app/voice")
    assert resp.status_code == 200
    assert resp.json() == {"service_id": "voice", "role": "backup"}

    # Route status API reports matching incident_id, role="backup", verified=True.
    route = env.client.get("/routes/voice").json()
    assert route["service_id"] == "voice"
    assert route["incident_id"] == incident_id
    assert route["role"] == "backup"
    assert route["verified"] is True

    # Other 3 services remain unaffected on primary.
    for other in ("internet", "sms", "ussd"):
        assert env.client.get(f"/routes/{other}").json()["role"] == "primary"
        assert env.client.get(f"/app/{other}").json() == {
            "service_id": other,
            "role": "primary",
        }


def test_wrong_backup_url_never_switches_route(env: GatewayTestEnv) -> None:
    incident_id = str(uuid4())
    env.primaries["voice"].set_unavailable()

    # Controller mistakenly points voice to internet's backup URL.
    env.controller.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "status": "ready",
        "backup_url": env.backups["internet"].url,
        "error": None,
    }

    env.router.sync_service("voice")

    # Gateway MUST refuse to switch.
    assert env.client.get("/routes/voice").json()["role"] == "primary"
    assert env.client.get("/app/voice").status_code == 503


def test_wrong_identity_or_redirect_never_switches_route(env: GatewayTestEnv) -> None:
    incident_id = str(uuid4())
    env.primaries["voice"].set_unavailable()
    env.controller.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "status": "ready",
        "backup_url": env.backups["voice"].url,
        "error": None,
    }

    # Case A: Wrong service_id on backup.
    env.backups["voice"].set_ok("sms", "backup")
    env.router.sync_service("voice")
    assert env.client.get("/routes/voice").json()["role"] == "primary"

    # Case B: Wrong role ("primary" instead of "backup").
    env.backups["voice"].set_ok("voice", "primary")
    env.router.sync_service("voice")
    assert env.client.get("/routes/voice").json()["role"] == "primary"

    # Case C: Redirect (302) pointing to a valid server must NEVER be followed.
    env.backups["voice"].redirect_location = env.backups["internet"].url
    env.router.sync_service("voice")
    assert env.client.get("/routes/voice").json()["role"] == "primary"


def test_rearm_rejected_before_five_healthy_samples(env: GatewayTestEnv) -> None:
    incident_id = str(uuid4())
    env.primaries["voice"].set_unavailable()
    env.controller.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "status": "ready",
        "backup_url": env.backups["voice"].url,
        "error": None,
    }
    env.router.sync_service("voice")
    assert env.client.get("/routes/voice").json()["role"] == "backup"

    # Primary is back, but Monitor only saw 3 healthy checks (return_eligible=False).
    env.primaries["voice"].set_ok("voice", "primary")
    env.monitor.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "accepted": True,
        "return_healthy_streak": 3,
        "return_eligible": False,
    }

    resp = env.client.post("/rearm/voice")
    assert resp.status_code == 409
    assert env.client.get("/routes/voice").json()["role"] == "backup"
    assert env.controller.reset_requests == []


def test_failed_return_preserves_healthy_backup_and_never_triggers_reset(
    env: GatewayTestEnv,
) -> None:
    incident_id = str(uuid4())
    env.primaries["voice"].set_unavailable()
    env.controller.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "status": "ready",
        "backup_url": env.backups["voice"].url,
        "error": None,
    }
    env.router.sync_service("voice")
    assert env.client.get("/routes/voice").json()["role"] == "backup"

    # Monitor marked eligible, BUT primary fails at the moment of return!
    env.monitor.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "accepted": True,
        "return_healthy_streak": 5,
        "return_eligible": True,
    }
    env.primaries["voice"].set_unavailable()

    resp = env.client.post("/rearm/voice")
    assert resp.status_code == 503

    # Healthy backup stays active, client keeps getting 200 from backup, and ZERO resets sent!
    route = env.client.get("/routes/voice").json()
    assert route["role"] == "backup"
    assert route["verified"] is True
    assert route["incident_id"] == incident_id
    assert env.client.get("/app/voice").json() == {"service_id": "voice", "role": "backup"}
    assert env.controller.reset_requests == []


def test_successful_rearm_verifies_primary_and_resets_controller(
    env: GatewayTestEnv,
) -> None:
    incident_id = str(uuid4())
    env.primaries["voice"].set_unavailable()
    env.controller.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "status": "ready",
        "backup_url": env.backups["voice"].url,
        "error": None,
    }
    env.router.sync_service("voice")
    assert env.client.get("/app/voice").json()["role"] == "backup"

    # Primary recovers + Monitor confirms 5 consecutive healthy samples.
    env.primaries["voice"].set_ok("voice", "primary")
    env.monitor.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "accepted": True,
        "return_healthy_streak": 5,
        "return_eligible": True,
    }

    resp = env.client.post("/rearm/voice")
    assert resp.status_code == 200
    route = resp.json()
    assert route["service_id"] == "voice"
    assert route["role"] == "primary"
    assert route["verified"] is True
    assert route["incident_id"] is None

    # Controller received exactly one matching reset request (and verified route during reset!).
    assert len(env.controller.reset_requests) == 1
    assert env.controller.reset_requests[0]["payload"] == {
        "incident_id": incident_id,
        "service_id": "voice",
    }

    # Same client URL now serves primary again!
    assert env.client.get("/app/voice").json() == {"service_id": "voice", "role": "primary"}


def test_controller_reset_failure_keeps_incident_id_for_safe_retry(
    env: GatewayTestEnv,
) -> None:
    incident_id = str(uuid4())
    env.primaries["voice"].set_unavailable()
    env.controller.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "status": "ready",
        "backup_url": env.backups["voice"].url,
        "error": None,
    }
    env.router.sync_service("voice")

    env.primaries["voice"].set_ok("voice", "primary")
    env.monitor.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "accepted": True,
        "return_healthy_streak": 5,
        "return_eligible": True,
    }

    # First reset attempt fails with 503 (e.g. worker release temporarily failed).
    env.controller.reset_status_override = 503
    first = env.client.post("/rearm/voice")
    assert first.status_code == 503
    route = env.client.get("/routes/voice").json()
    assert route["role"] == "primary"
    assert route["verified"] is True
    assert route["incident_id"] == incident_id

    # Retry succeeds with the exact same incident_id!
    env.controller.reset_status_override = None
    second = env.client.post("/rearm/voice")
    assert second.status_code == 200
    assert second.json()["incident_id"] is None
    assert len(env.controller.reset_requests) == 2
    assert env.controller.reset_requests[1]["payload"]["incident_id"] == incident_id


def test_sync_service_in_flight_does_not_overwrite_approved_rearm(
    env: GatewayTestEnv,
) -> None:
    """Reproduces PR #42 race: sync_service finishing during or after /rearm must never undo primary."""
    incident_id = str(uuid4())
    env.primaries["voice"].set_unavailable()
    env.controller.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "status": "ready",
        "backup_url": env.backups["voice"].url,
        "error": None,
    }
    env.router.sync_service("voice")
    assert env.client.get("/routes/voice").json()["role"] == "backup"

    # Primary recovers and Monitor marks it return-eligible.
    env.primaries["voice"].set_ok("voice", "primary")
    env.monitor.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "accepted": True,
        "return_healthy_streak": 5,
        "return_eligible": True,
    }

    # Pause sync_service mid-flight inside backup /health verification.
    entered_backup_check = threading.Event()
    release_backup_check = threading.Event()

    def pause_once(path: str) -> None:
        if path == "/health" and not entered_backup_check.is_set():
            entered_backup_check.set()
            release_backup_check.wait(timeout=5.0)

    env.backups["voice"].before_reply_hook = pause_once

    sync_thread = threading.Thread(target=env.router.sync_service, args=("voice",), daemon=True)
    sync_thread.start()
    assert entered_backup_check.wait(timeout=2.0)

    # While sync_service is mid-flight, let Controller release sync_service right BEFORE
    # Controller checks GET /routes/voice — so sync_service races directly against /rearm!
    def release_sync_during_reset(_service_id: str) -> None:
        release_backup_check.set()
        sync_thread.join(timeout=2.0)

    env.controller.reset_hook = release_sync_during_reset

    resp = env.client.post("/rearm/voice")
    assert resp.status_code == 200
    route = env.client.get("/routes/voice").json()
    assert route["role"] == "primary"
    assert route["verified"] is True
    assert route["incident_id"] is None
    assert env.client.get("/app/voice").json() == {"service_id": "voice", "role": "primary"}


def test_reset_uses_longer_reset_timeout_than_normal_request_timeout(
    env: GatewayTestEnv,
) -> None:
    """Reproduces PR #42/#43 reset timeout: POST /reset must use reset_timeout_seconds (65s default)."""
    assert DEFAULT_RESET_TIMEOUT_SECONDS == 65.0

    incident_id = str(uuid4())
    # Rebuild router with tight normal timeout (0.25s) and generous reset timeout (1.5s).
    config = GatewayConfig(
        services=env.router.config.services,
        controller_url=env.controller.url,
        monitor_url=env.monitor.url,
        request_timeout_seconds=0.25,
        reset_timeout_seconds=1.5,
    )
    router = GatewayRouter(config)
    app = create_app(router, run_background_loop=False)
    client = TestClient(app)
    env.controller.route_verifier = lambda svc: router.route_state(svc).to_dict()

    env.primaries["voice"].set_unavailable()
    env.controller.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "status": "ready",
        "backup_url": env.backups["voice"].url,
        "error": None,
    }
    router.sync_service("voice")

    env.primaries["voice"].set_ok("voice", "primary")
    env.monitor.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "accepted": True,
        "return_healthy_streak": 5,
        "return_eligible": True,
    }

    # Simulate Docker backup removal taking 0.45s (> 0.25s request timeout, < 1.5s reset timeout).
    slow_done = threading.Event()
    env.controller.reset_hook = lambda _svc: slow_done.wait(0.45)

    resp = client.post("/rearm/voice")
    assert resp.status_code == 200
    assert resp.json()["role"] == "primary"
    assert resp.json()["incident_id"] is None


def test_sync_service_and_rearm_self_heal_stale_incident_if_controller_already_reset(
    env: GatewayTestEnv,
) -> None:
    """If a 204 reply is lost after Control finished reset, Gateway clears the stale incident_id."""
    incident_id = str(uuid4())
    env.primaries["voice"].set_unavailable()
    env.controller.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "status": "ready",
        "backup_url": env.backups["voice"].url,
        "error": None,
    }
    env.router.sync_service("voice")

    env.primaries["voice"].set_ok("voice", "primary")
    env.monitor.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "accepted": True,
        "return_healthy_streak": 5,
        "return_eligible": True,
    }

    # First rearm fails on Gateway side (503), leaving primary active with stale incident_id.
    env.controller.reset_status_override = 503
    assert env.client.post("/rearm/voice").status_code == 503
    assert env.client.get("/routes/voice").json()["incident_id"] == incident_id

    # Meanwhile Control actually completed reset and Monitor closed the incident!
    env.controller.reset_status_override = None
    env.controller.services["voice"] = {
        "service_id": "voice",
        "incident_id": None,
        "status": "primary",
        "backup_url": None,
        "error": None,
    }
    env.monitor.services["voice"] = {
        "service_id": "voice",
        "incident_id": None,
        "accepted": False,
        "return_healthy_streak": 0,
        "return_eligible": False,
    }

    # sync_service self-heals the stale incident_id automatically.
    healed = env.router.sync_service("voice")
    assert healed.role == "primary"
    assert healed.verified is True
    assert healed.incident_id is None


def test_concurrent_rearm_for_same_service_rejected_with_409(
    env: GatewayTestEnv,
) -> None:
    incident_id = str(uuid4())
    env.primaries["voice"].set_unavailable()
    env.controller.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "status": "ready",
        "backup_url": env.backups["voice"].url,
        "error": None,
    }
    env.router.sync_service("voice")

    env.primaries["voice"].set_ok("voice", "primary")
    env.monitor.services["voice"] = {
        "service_id": "voice",
        "incident_id": incident_id,
        "accepted": True,
        "return_healthy_streak": 5,
        "return_eligible": True,
    }

    in_reset = threading.Event()
    allow_reset_finish = threading.Event()

    def hold_reset(_svc: str) -> None:
        in_reset.set()
        allow_reset_finish.wait(timeout=5.0)

    env.controller.reset_hook = hold_reset

    first_status: list[int] = []

    def run_first() -> None:
        r = env.client.post("/rearm/voice")
        first_status.append(r.status_code)

    t1 = threading.Thread(target=run_first, daemon=True)
    t1.start()
    assert in_reset.wait(timeout=2.0)

    # Second concurrent /rearm/voice must be rejected immediately with 409.
    second = env.client.post("/rearm/voice")
    assert second.status_code == 409

    allow_reset_finish.set()
    t1.join(timeout=2.0)
    assert first_status == [200]
