"""Deterministic tests for Monitor health classification (Issue #1)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from monitor.classifier import HealthClassifier
from monitor.config import (
    HeartbeatTarget,
    MonitorConfig,
    PrimaryTarget,
    default_config,
    load_config,
)
from monitor.probe import ProbeStatus, probe_heartbeat, probe_primary


class FakeClock:
    """Injected clock so tests jump forward in time deterministically."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


class FixtureEndpoint:
    """Tiny local HTTP server simulating one primary service or guest heartbeat."""

    def __init__(self, initial_body: dict[str, Any]) -> None:
        self.status_code: int = 200
        self.body: dict[str, Any] | str = dict(initial_body)
        self.delay_seconds: float = 0.0
        self.redirect_location: str | None = None
        self._stop_event = threading.Event()
        self._running = False

        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if fixture.delay_seconds > 0:
                    fixture._stop_event.wait(fixture.delay_seconds)
                    if fixture._stop_event.is_set():
                        return

                if fixture.redirect_location is not None:
                    self.send_response(302)
                    self.send_header("Location", fixture.redirect_location)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                if isinstance(fixture.body, str):
                    payload = fixture.body.encode("utf-8")
                else:
                    payload = json.dumps(fixture.body).encode("utf-8")

                self.send_response(fixture.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except OSError:
                    pass

            def log_message(self, *_: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/health"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._thread.start()
        self._running = True

    def set_ok(self, body: dict[str, Any]) -> None:
        self.status_code = 200
        self.body = dict(body)
        self.delay_seconds = 0.0
        self.redirect_location = None

    def set_unavailable(self) -> None:
        self.status_code = 503
        self.body = {"error": "simulated outage"}
        self.delay_seconds = 0.0
        self.redirect_location = None

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self._stop_event.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


class LocalLabFixtures:
    """Starts all 6 local HTTP fixtures (4 primaries + 2 heartbeats) on free ports."""

    def __init__(self) -> None:
        self.primaries = {
            name: FixtureEndpoint({"service_id": name, "role": "primary"})
            for name in ("voice", "internet", "sms", "ussd")
        }
        self.ramses_heartbeat = FixtureEndpoint({"site_id": "ramses"})
        self.backup_heartbeat = FixtureEndpoint({"site_id": "backup"})

    def build_config(
        self,
        *,
        probe_interval_seconds: float = 2.0,
        probe_timeout_seconds: float = 1.0,
        slow_threshold_seconds: float = 0.5,
        failure_threshold: int = 3,
    ) -> MonitorConfig:
        return MonitorConfig(
            primaries=tuple(
                PrimaryTarget(service_id=name, url=ep.url)
                for name, ep in self.primaries.items()
            ),
            ramses_heartbeat=HeartbeatTarget(
                site_id="ramses",
                url=self.ramses_heartbeat.url,
            ),
            backup_heartbeat=HeartbeatTarget(
                site_id="backup",
                url=self.backup_heartbeat.url,
            ),
            probe_interval_seconds=probe_interval_seconds,
            probe_timeout_seconds=probe_timeout_seconds,
            slow_threshold_seconds=slow_threshold_seconds,
            failure_threshold=failure_threshold,
        )

    def stop_all(self) -> None:
        for ep in self.primaries.values():
            ep.stop()
        self.ramses_heartbeat.stop()
        self.backup_heartbeat.stop()


@pytest.fixture
def lab() -> LocalLabFixtures:
    fixtures = LocalLabFixtures()
    try:
        yield fixtures
    finally:
        fixtures.stop_all()


@pytest.fixture
def timed_probes(lab: LocalLabFixtures):
    """Provide deterministic probe latency while retaining real HTTP cases in other tests."""
    clock = FakeClock()
    endpoints = {endpoint.url: endpoint for endpoint in (
        *lab.primaries.values(), lab.ramses_heartbeat, lab.backup_heartbeat,
    )}

    def reply(request: httpx.Request) -> httpx.Response:
        endpoint = endpoints[str(request.url)]
        clock.advance(endpoint.delay_seconds)
        return httpx.Response(endpoint.status_code, json=endpoint.body)

    with httpx.Client(transport=httpx.MockTransport(reply), trust_env=False) as client:
        yield client, clock


def run_rounds(classifier: HealthClassifier, clock: FakeClock, count: int) -> list:
    """Execute `count` probe rounds spaced by the configured 2-second interval."""
    decisions = []
    for i in range(count):
        if i > 0:
            clock.advance(classifier.config.probe_interval_seconds)
        decision = classifier.step()
        assert decision is not None
        decisions.append(decision)
    return decisions


def test_probe_interval_enforced_by_injected_clock(lab: LocalLabFixtures) -> None:
    clock = FakeClock(start=10.0)
    classifier = HealthClassifier(lab.build_config(), clock=clock)

    first = classifier.step()
    assert first is not None
    assert first.observed_at == 10.0
    assert classifier.next_probe_at == 12.0

    # Calling before 2.0 seconds have elapsed must not run a probe.
    clock.advance(1.9)
    assert classifier.step() is None

    # Once 2.0 seconds have elapsed, the next round runs.
    clock.advance(0.1)
    second = classifier.step()
    assert second is not None
    assert second.observed_at == 12.0


def test_single_primary_requires_three_consecutive_misses(lab: LocalLabFixtures) -> None:
    clock = FakeClock()
    classifier = HealthClassifier(lab.build_config(), clock=clock)

    lab.primaries["voice"].set_unavailable()

    d1, d2, d3 = run_rounds(classifier, clock, 3)

    # Miss 1 and 2 must not trigger recovery.
    assert d1.services["voice"].consecutive_misses == 1
    assert d1.recovery_services == ()
    assert d2.services["voice"].consecutive_misses == 2
    assert d2.recovery_services == ()

    # Miss 3 qualifies ONLY voice; other 3 services stay healthy.
    assert d3.services["voice"].consecutive_misses == 3
    assert d3.recovery_services == ("voice",)
    for other in ("internet", "sms", "ussd"):
        assert d3.services[other].consecutive_misses == 0
        assert not d3.services[other].unreachable
    assert d3.active_alerts == ()


def test_slow_200_raises_warning_and_resets_miss_count(lab: LocalLabFixtures, timed_probes) -> None:
    clock = FakeClock()
    config = lab.build_config(probe_timeout_seconds=0.30, slow_threshold_seconds=0.10)
    client, latency_clock = timed_probes
    classifier = HealthClassifier(config, clock=clock, client=client, latency_clock=latency_clock)

    # Two consecutive misses on voice.
    lab.primaries["voice"].set_unavailable()
    d1, d2 = run_rounds(classifier, clock, 2)
    assert d2.services["voice"].consecutive_misses == 2
    assert d2.recovery_services == ()

    # Third probe is a slow 200 (0.15s < 0.30s deadline, >= 0.10s slow threshold).
    lab.primaries["voice"].set_ok({"service_id": "voice", "role": "primary"})
    lab.primaries["voice"].delay_seconds = 0.15
    clock.advance(2.0)
    d3 = classifier.step()
    assert d3 is not None
    assert d3.services["voice"].last_status is ProbeStatus.SLOW
    assert d3.services["voice"].consecutive_misses == 0
    assert d3.services["voice"].slow_warning is True
    assert d3.recovery_services == ()
    assert any(
        w.code == "SLOW_RESPONSE" and w.service_id == "voice"
        for w in d3.warnings
    )

    # Next miss starts back at 1 (proving the slow 200 truly cleared the miss count).
    lab.primaries["voice"].set_unavailable()
    clock.advance(2.0)
    d4 = classifier.step()
    assert d4 is not None
    assert d4.services["voice"].consecutive_misses == 1
    assert d4.recovery_services == ()


def test_miss_causes_identity_redirect_invalid_json_timeout_and_connection_error(
    lab: LocalLabFixtures,
) -> None:
    voice = lab.primaries["voice"]
    target = PrimaryTarget(service_id="voice", url=voice.url)

    # 1. Wrong service_id
    voice.set_ok({"service_id": "sms", "role": "primary"})
    res = probe_primary(target)
    assert res.status is ProbeStatus.MISS and res.reason == "wrong_identity"

    # 2. Wrong role ("backup" instead of "primary")
    voice.set_ok({"service_id": "voice", "role": "backup"})
    res = probe_primary(target)
    assert res.status is ProbeStatus.MISS and res.reason == "wrong_identity"

    # 3. Redirect (302) must NOT be followed
    voice.redirect_location = lab.primaries["internet"].url
    res = probe_primary(target)
    assert res.status is ProbeStatus.MISS and res.reason == "status_302"

    # 4. Invalid JSON
    voice.redirect_location = None
    voice.status_code = 200
    voice.body = "not-json"
    res = probe_primary(target)
    assert res.status is ProbeStatus.MISS and res.reason == "invalid_json"

    # 5. Wrong heartbeat site_id
    hb_ep = lab.ramses_heartbeat
    hb_ep.set_ok({"site_id": "backup"})
    hb_res = probe_heartbeat(HeartbeatTarget(site_id="ramses", url=hb_ep.url))
    assert hb_res.status is ProbeStatus.MISS and hb_res.reason == "wrong_identity"

    # 6. Timeout exceeding deadline
    voice.set_ok({"service_id": "voice", "role": "primary"})
    voice.delay_seconds = 0.35
    res = probe_primary(target, timeout_seconds=0.15, slow_threshold_seconds=0.05)
    assert res.status is ProbeStatus.MISS and res.reason == "timeout"

    # 7. Connection accepted then immediately closed (matches QEMU when guest port is closed)
    import socket

    drop_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    drop_sock.bind(("127.0.0.1", 0))
    drop_port = drop_sock.getsockname()[1]
    drop_sock.listen(1)

    def accept_and_close() -> None:
        conn, _ = drop_sock.accept()
        conn.close()
        drop_sock.close()

    drop_thread = threading.Thread(target=accept_and_close, daemon=True)
    drop_thread.start()
    res = probe_primary(
        PrimaryTarget(service_id="voice", url=f"http://127.0.0.1:{drop_port}/health")
    )
    drop_thread.join(timeout=1.0)
    assert res.status is ProbeStatus.MISS and res.reason == "connection_error"

    # 8. Stopped server (refused immediately on Linux, connect-timeout on Windows within 1s)
    voice.stop()
    res = probe_primary(target, timeout_seconds=0.20, slow_threshold_seconds=0.05)
    assert res.status is ProbeStatus.MISS and res.reason in ("connection_error", "timeout")


def test_ramses_heartbeat_only_failure_never_requests_recovery(
    lab: LocalLabFixtures,
) -> None:
    clock = FakeClock()
    classifier = HealthClassifier(lab.build_config(), clock=clock)

    lab.ramses_heartbeat.set_unavailable()

    d1, d2, d3, d4 = run_rounds(classifier, clock, 4)

    # Never requests recovery even after 3+ misses on Ramses heartbeat.
    for decision in (d1, d2, d3, d4):
        assert decision.recovery_services == ()

    # Raises heartbeat-loss alert once at miss 3, never SITE_UNREACHABLE.
    assert d3.ramses_heartbeat_reachable is False
    assert [a.code for a in d3.new_alerts] == ["RAMSES_HEARTBEAT_LOST"]
    assert all(a.code != "SITE_UNREACHABLE" for a in d3.active_alerts)
    assert d4.new_alerts == ()


def test_all_four_primaries_fail_while_ramses_heartbeat_responds(
    lab: LocalLabFixtures,
) -> None:
    clock = FakeClock()
    classifier = HealthClassifier(lab.build_config(), clock=clock)

    for ep in lab.primaries.values():
        ep.set_unavailable()

    _, _, d3 = run_rounds(classifier, clock, 3)

    # All four services qualify for recovery, heartbeat remains reachable, no SITE_UNREACHABLE.
    assert d3.recovery_services == ("voice", "internet", "sms", "ussd")
    assert d3.ramses_heartbeat_reachable is True
    assert d3.active_alerts == ()
    assert d3.new_alerts == ()


def test_site_unreachable_emitted_once_per_outage_episode(
    lab: LocalLabFixtures,
) -> None:
    clock = FakeClock()
    classifier = HealthClassifier(lab.build_config(), clock=clock)

    # Whole Ramses VM unreachable: all 4 primaries + Ramses heartbeat down.
    for ep in lab.primaries.values():
        ep.set_unavailable()
    lab.ramses_heartbeat.set_unavailable()

    d1, d2, d3, d4, d5 = run_rounds(classifier, clock, 5)

    assert d1.active_alerts == ()
    assert d2.active_alerts == ()

    # Round 3: all 4 services qualify AND SITE_UNREACHABLE is emitted once.
    assert d3.recovery_services == ("voice", "internet", "sms", "ussd")
    assert d3.ramses_heartbeat_reachable is False
    site_alerts_d3 = [a for a in d3.new_alerts if a.code == "SITE_UNREACHABLE"]
    assert len(site_alerts_d3) == 1
    assert site_alerts_d3[0].site_id == "ramses"
    assert site_alerts_d3[0].service_id is None

    # Rounds 4 and 5: still active, but NOT emitted again.
    assert all(a.code != "SITE_UNREACHABLE" for a in d4.new_alerts)
    assert all(a.code != "SITE_UNREACHABLE" for a in d5.new_alerts)
    assert any(a.code == "SITE_UNREACHABLE" for a in d4.active_alerts)
    assert any(a.code == "SITE_UNREACHABLE" for a in d5.active_alerts)

    # Recover Ramses -> episode clears.
    for name, ep in lab.primaries.items():
        ep.set_ok({"service_id": name, "role": "primary"})
    lab.ramses_heartbeat.set_ok({"site_id": "ramses"})
    clock.advance(2.0)
    recovered = classifier.step()
    assert recovered is not None
    assert recovered.recovery_services == ()
    assert recovered.active_alerts == ()

    # A second outage episode emits SITE_UNREACHABLE once again.
    for ep in lab.primaries.values():
        ep.set_unavailable()
    lab.ramses_heartbeat.set_unavailable()
    clock.advance(2.0)
    _, _, second_outage = run_rounds(classifier, clock, 3)
    assert any(a.code == "SITE_UNREACHABLE" for a in second_outage.new_alerts)


def test_backup_heartbeat_failure_raises_alert_only(lab: LocalLabFixtures) -> None:
    clock = FakeClock()
    classifier = HealthClassifier(lab.build_config(), clock=clock)

    lab.backup_heartbeat.set_unavailable()

    d1, d2, d3, d4 = run_rounds(classifier, clock, 4)

    for decision in (d1, d2, d3, d4):
        assert decision.recovery_services == ()
        assert decision.ramses_heartbeat_reachable is True

    assert d3.backup_heartbeat_reachable is False
    assert [a.code for a in d3.new_alerts] == ["BACKUP_HEARTBEAT_LOST"]
    assert d3.new_alerts[0].site_id == "backup"
    assert d3.new_alerts[0].service_id is None
    assert d4.new_alerts == ()


def test_config_defaults_yaml_loading_and_validation(tmp_path: Path) -> None:
    cfg = default_config()
    assert [p.service_id for p in cfg.primaries] == ["voice", "internet", "sms", "ussd"]
    assert cfg.ramses_heartbeat.url == "http://127.0.0.1:9000/health"
    assert cfg.backup_heartbeat.url == "http://127.0.0.1:9100/health"
    assert cfg.probe_interval_seconds == 2.0
    assert cfg.probe_timeout_seconds == 1.0
    assert cfg.failure_threshold == 3

    yaml_file = tmp_path / "services.yaml"
    yaml_file.write_text(
        "heartbeat_ports: {ramses: 9200, backup: 9300}\n"
        "services:\n"
        "  voice: {primary_port: 9201}\n"
        "  internet: {primary_port: 9202}\n",
        encoding="utf-8",
    )
    loaded = load_config(yaml_file)
    assert loaded.ramses_heartbeat.url == "http://127.0.0.1:9200/health"
    assert loaded.backup_heartbeat.url == "http://127.0.0.1:9300/health"
    assert [p.url for p in loaded.primaries] == [
        "http://127.0.0.1:9201/health",
        "http://127.0.0.1:9202/health",
    ]

    with pytest.raises(ValueError):
        MonitorConfig(
            primaries=cfg.primaries,
            ramses_heartbeat=cfg.ramses_heartbeat,
            backup_heartbeat=cfg.backup_heartbeat,
            probe_timeout_seconds=1.0,
            slow_threshold_seconds=1.5,
        )
