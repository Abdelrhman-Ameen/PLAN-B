"""Deterministic tests for Monitor incident reporting and GET /alerts API (Issue #5)."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from monitor.api import create_app
from monitor.classifier import HealthClassifier
from monitor.config import DEFAULT_MONITOR_PORT
from monitor.notifier import IncidentReporter
from tests.monitor.test_classifier import FakeClock, LocalLabFixtures, timed_probes


class FakeControllerServer:
    """Local HTTP fake implementing Controller POST /incidents and GET /services/{id}."""

    def __init__(self) -> None:
        self.received_posts: list[dict[str, Any]] = []
        self.fail_next_posts: int = 0
        self.failure_status: int = 503
        self.services: dict[str, dict[str, Any]] = {
            name: {"service_id": name, "status": "primary", "incident_id": None}
            for name in ("voice", "internet", "sms", "ussd")
        }
        self._lock = threading.Lock()
        controller = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                if self.path != "/incidents":
                    self._reply(404, {"error": "not found"})
                    return

                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))

                with controller._lock:
                    controller.received_posts.append(dict(payload))
                    if controller.fail_next_posts > 0:
                        controller.fail_next_posts -= 1
                        self._reply(controller.failure_status, {"error": "temporary failure"})
                        return

                    service_id = payload.get("service_id")
                    incident_id = payload.get("incident_id")
                    if service_id not in controller.services:
                        self._reply(404, {"error": "unknown service"})
                        return

                    # Validate UUID format just like orchestrator/api.py.
                    try:
                        UUID(str(incident_id))
                    except ValueError:
                        self._reply(422, {"error": "invalid uuid"})
                        return

                    current = controller.services[service_id]
                    if (
                        current["incident_id"] is not None
                        and current["incident_id"] != incident_id
                    ):
                        self._reply(409, {"error": "conflicting incident_id"})
                        return

                    current["incident_id"] = incident_id
                    current["status"] = "ready"

                self._reply(202, {"incident_id": incident_id, "service_id": service_id})

            def do_GET(self) -> None:
                if self.path.startswith("/services/"):
                    service_id = self.path.removeprefix("/services/")
                    with controller._lock:
                        info = controller.services.get(service_id)
                    if info is None:
                        self._reply(404, {"error": "unknown service"})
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
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._thread.start()

    def reset_service(self, service_id: str) -> None:
        """Simulate confirmed Controller reset returning a service back to primary."""
        with self._lock:
            self.services[service_id] = {
                "service_id": service_id,
                "status": "primary",
                "incident_id": None,
            }

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


@pytest.fixture
def lab() -> LocalLabFixtures:
    fixtures = LocalLabFixtures()
    try:
        yield fixtures
    finally:
        fixtures.stop_all()


@pytest.fixture
def fake_controller() -> FakeControllerServer:
    server = FakeControllerServer()
    try:
        yield server
    finally:
        server.stop()


def _make_reporter(
    lab: LocalLabFixtures,
    controller: FakeControllerServer,
    clock: FakeClock,
    *,
    probe_timeout_seconds: float = 1.0,
    slow_threshold_seconds: float = 0.5,
) -> IncidentReporter:
    base_cfg = lab.build_config(
        probe_timeout_seconds=probe_timeout_seconds,
        slow_threshold_seconds=slow_threshold_seconds,
    )
    config = type(base_cfg)(
        primaries=base_cfg.primaries,
        ramses_heartbeat=base_cfg.ramses_heartbeat,
        backup_heartbeat=base_cfg.backup_heartbeat,
        probe_interval_seconds=base_cfg.probe_interval_seconds,
        probe_timeout_seconds=base_cfg.probe_timeout_seconds,
        slow_threshold_seconds=base_cfg.slow_threshold_seconds,
        failure_threshold=base_cfg.failure_threshold,
        controller_url=controller.url,
    )
    classifier = HealthClassifier(config, clock=clock)
    return IncidentReporter(
        classifier,
        wall_clock=lambda: datetime(2026, 12, 26, 0, 0, int(clock()), tzinfo=timezone.utc),
    )


def _step_rounds(reporter: IncidentReporter, clock: FakeClock, count: int) -> list:
    results = []
    for _ in range(count):
        if reporter.classifier.next_probe_at is not None:
            clock.advance(reporter.config.probe_interval_seconds)
        res = reporter.step()
        assert res is not None
        results.append(res)
    return results


def test_four_simultaneous_failures_emit_four_distinct_incidents_once_and_ignore_heartbeats(
    lab: LocalLabFixtures,
    fake_controller: FakeControllerServer,
) -> None:
    clock = FakeClock()
    reporter = _make_reporter(lab, fake_controller, clock)

    # All 4 primaries AND both heartbeats go down simultaneously.
    for ep in lab.primaries.values():
        ep.set_unavailable()
    lab.ramses_heartbeat.set_unavailable()
    lab.backup_heartbeat.set_unavailable()

    # Run 6 rounds (miss 1, 2, 3, 4, 5, 6).
    _step_rounds(reporter, clock, 6)

    # Exactly 4 incidents posted total — one per primary service, zero for heartbeats.
    assert len(fake_controller.received_posts) == 4
    posted_services = {post["service_id"] for post in fake_controller.received_posts}
    assert posted_services == {"voice", "internet", "sms", "ussd"}

    # Every incident_id is a valid, distinct UUID.
    posted_ids = [post["incident_id"] for post in fake_controller.received_posts]
    assert len(set(posted_ids)) == 4
    for incident_id in posted_ids:
        assert str(UUID(incident_id)) == incident_id

    # Heartbeat alerts remain active, separate from service incidents.
    alert_codes = {a["code"] for a in reporter.active_alerts()}
    assert {"SITE_UNREACHABLE", "RAMSES_HEARTBEAT_LOST", "BACKUP_HEARTBEAT_LOST"} <= alert_codes


def test_retry_reuses_exact_same_incident_id_until_controller_accepts(
    lab: LocalLabFixtures,
    fake_controller: FakeControllerServer,
) -> None:
    clock = FakeClock()
    reporter = _make_reporter(lab, fake_controller, clock)

    # Controller rejects the first two POST attempts with 503.
    fake_controller.fail_next_posts = 2
    lab.primaries["voice"].set_unavailable()

    # Round 1 & 2: not at 3 misses yet -> 0 posts.
    _step_rounds(reporter, clock, 2)
    assert fake_controller.received_posts == []

    # Round 3: miss 3 -> 1st POST fails with 503 (incident stays unaccepted).
    _step_rounds(reporter, clock, 1)
    assert len(fake_controller.received_posts) == 1
    first_id = fake_controller.received_posts[0]["incident_id"]
    state = reporter.service_incident("voice")
    assert state.incident_id == first_id
    assert state.accepted is False
    assert state.last_error == "controller_status_503"

    # Round 4: retry #1 fails with 503, reusing the EXACT same incident_id.
    _step_rounds(reporter, clock, 1)
    assert len(fake_controller.received_posts) == 2
    assert fake_controller.received_posts[1]["incident_id"] == first_id
    assert reporter.service_incident("voice").accepted is False

    # Round 5: retry #2 succeeds with 202, still reusing the EXACT same incident_id.
    _step_rounds(reporter, clock, 1)
    assert len(fake_controller.received_posts) == 3
    assert fake_controller.received_posts[2]["incident_id"] == first_id
    state = reporter.service_incident("voice")
    assert state.accepted is True
    assert state.last_error is None

    # Round 6: already accepted -> no more POSTs sent.
    _step_rounds(reporter, clock, 1)
    assert len(fake_controller.received_posts) == 3


def test_five_consecutive_healthy_samples_required_and_reset_on_miss(
    lab: LocalLabFixtures,
    fake_controller: FakeControllerServer,
) -> None:
    clock = FakeClock()
    reporter = _make_reporter(lab, fake_controller, clock)

    # Trigger outage on voice.
    lab.primaries["voice"].set_unavailable()
    _step_rounds(reporter, clock, 3)
    assert reporter.service_incident("voice").accepted is True
    assert reporter.service_incident("voice").return_eligible is False

    # Primary comes back for 4 consecutive healthy samples -> NOT eligible yet.
    lab.primaries["voice"].set_ok({"service_id": "voice", "role": "primary"})
    _step_rounds(reporter, clock, 4)
    state = reporter.service_incident("voice")
    assert state.return_healthy_streak == 4
    assert state.return_eligible is False

    # One miss interrupts the streak -> counter MUST reset to 0!
    lab.primaries["voice"].set_unavailable()
    _step_rounds(reporter, clock, 1)
    state = reporter.service_incident("voice")
    assert state.return_healthy_streak == 0
    assert state.return_eligible is False

    # Now deliver 4 healthy samples (still not eligible), then the 5th (eligible!).
    lab.primaries["voice"].set_ok({"service_id": "voice", "role": "primary"})
    _step_rounds(reporter, clock, 4)
    assert reporter.service_incident("voice").return_eligible is False

    _step_rounds(reporter, clock, 1)
    state = reporter.service_incident("voice")
    assert state.return_healthy_streak == 5
    assert state.return_eligible is True

    # Still only 1 incident ever posted for this outage.
    assert len(fake_controller.received_posts) == 1


def test_rearm_after_confirmed_reset_allows_fresh_incident_on_next_outage(
    lab: LocalLabFixtures,
    fake_controller: FakeControllerServer,
) -> None:
    clock = FakeClock()
    reporter = _make_reporter(lab, fake_controller, clock)

    # Outage #1 on voice.
    lab.primaries["voice"].set_unavailable()
    _step_rounds(reporter, clock, 3)
    first_id = reporter.service_incident("voice").incident_id
    assert first_id is not None

    # Primary recovers for 5 checks, but Controller has NOT reset yet.
    lab.primaries["voice"].set_ok({"service_id": "voice", "role": "primary"})
    _step_rounds(reporter, clock, 5)
    assert reporter.service_incident("voice").return_eligible is True
    assert reporter.sync_resets() == []
    assert reporter.service_incident("voice").incident_id == first_id

    # Controller confirms reset (status returns to "primary", incident_id cleared).
    fake_controller.reset_service("voice")
    assert reporter.sync_resets() == ["voice"]
    rearmed = reporter.service_incident("voice")
    assert rearmed.incident_id is None
    assert rearmed.accepted is False
    assert rearmed.return_healthy_streak == 0
    assert rearmed.return_eligible is False

    # Outage #2 on voice -> generates and sends a brand-new distinct UUID!
    lab.primaries["voice"].set_unavailable()
    _step_rounds(reporter, clock, 3)
    second_id = reporter.service_incident("voice").incident_id
    assert second_id is not None
    assert second_id != first_id
    assert len(fake_controller.received_posts) == 2


def test_get_alerts_endpoint_publishes_shared_alert_fields_and_clears_on_recovery(
    lab: LocalLabFixtures,
    fake_controller: FakeControllerServer,
    timed_probes,
) -> None:
    assert DEFAULT_MONITOR_PORT == 8001

    clock = FakeClock()
    reporter = _make_reporter(
        lab,
        fake_controller,
        clock,
        probe_timeout_seconds=0.30,
        slow_threshold_seconds=0.10,
    )
    reporter.classifier.client, reporter.classifier.latency_clock = timed_probes
    app = create_app(reporter, run_background_loop=False)
    client = TestClient(app)

    # Initially healthy -> GET /alerts is empty.
    _step_rounds(reporter, clock, 1)
    resp = client.get("/alerts")
    assert resp.status_code == 200
    assert resp.json() == []

    # Trigger slow warning on voice + Backup heartbeat loss (3 misses).
    lab.primaries["voice"].delay_seconds = 0.15
    lab.backup_heartbeat.set_unavailable()
    _step_rounds(reporter, clock, 3)

    resp = client.get("/alerts")
    assert resp.status_code == 200
    alerts = resp.json()
    assert len(alerts) == 2

    # Every alert must expose the exact shared contract fields.
    for alert in alerts:
        assert set(alert.keys()) == {"code", "site_id", "service_id", "observed_at"}
        assert alert["observed_at"].endswith("Z")

    by_code = {a["code"]: a for a in alerts}
    assert by_code["BACKUP_HEARTBEAT_LOST"]["site_id"] == "backup"
    assert by_code["BACKUP_HEARTBEAT_LOST"]["service_id"] is None
    assert by_code["SLOW_RESPONSE"]["site_id"] == "ramses"
    assert by_code["SLOW_RESPONSE"]["service_id"] == "voice"

    # Also verify GET /services/{service_id} and unknown service 404.
    svc_resp = client.get("/services/voice")
    assert svc_resp.status_code == 200
    assert svc_resp.json()["service_id"] == "voice"
    assert client.get("/services/unknown").status_code == 404

    # Recover both -> GET /alerts becomes empty again.
    lab.primaries["voice"].delay_seconds = 0.0
    lab.backup_heartbeat.set_ok({"site_id": "backup"})
    _step_rounds(reporter, clock, 1)
    assert client.get("/alerts").json() == []
