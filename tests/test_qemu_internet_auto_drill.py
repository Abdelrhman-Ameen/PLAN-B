import json

import pytest

from qemu_lab import control, deploy, internet_auto_drill as drill, internet_drill, lab
from qemu_lab.services import BACKUP, PRIMARY

ID = "cfa506f7-3473-4131-9b59-8387a40860c6"
EMPTY = {"cpu": 0, "ram_mib": 0}


class FakeLab:
    """In-memory Control programs, worker and primaries. Also acts as the Control context."""

    def __init__(self):
        self.primaries = set(PRIMARY)
        self.backup = self.incident = None
        self.outage_seen = self.running = False
        self.releases = []
        self.recovers = True
        self.rearm_status = 200
        self.leaks_reservation = False
        self.extra_incident = None

    def __enter__(self):
        self.running = True

    def __exit__(self, *_):
        self.running = False

    def serves(self, service, role):
        return service in self.primaries if role == "primary" else bool(self.backup) and service == "internet"

    def request(self, url, body=None, method="GET", timeout=1):
        port, _, path = url.split("//")[1].partition(":")[2].partition("/")
        action, _, service = path.partition("/")
        if port in ("8000", "8001", "8080") and not self.running:
            return None, None
        if path == "lab/stop/internet":
            self.primaries.discard("internet")
            self.incident = ID
            return 204, None
        if port == "8001":
            incident = self.incident if service == "internet" else ID if service == self.extra_incident else None
            return 200, {"incident_id": incident, "accepted": bool(incident) and self.outage_seen,
                         "return_eligible": "internet" in self.primaries}
        if action == "app":
            if service == "internet" and self.incident:
                if not self.backup:
                    self.outage_seen = True
                    return 503, {"error": "No usable route available."}
                return 200, {"service_id": service, "role": "backup"}
            return 200, {"service_id": service, "role": "primary"}
        if action == "routes":
            return 200, {"role": "backup" if self.incident else "primary", "incident_id": self.incident,
                         "verified": True}
        if action == "rearm":
            if self.rearm_status == 200:
                self.incident = self.backup = None
            return self.rearm_status, None
        if action == "budget":
            held = self.incident or (self.leaks_reservation and self.outage_seen)
            return 200, {"total": {"cpu": 1, "ram_mib": 1024},
                         "reserved": {"cpu": 1, "ram_mib": 1024} if held else EMPTY, "queue": []}
        if action == "services":
            if service != "internet" or not self.incident:
                return 200, {"status": "primary", "incident_id": None}
            self.backup = ID if self.recovers else None
            return 200, {"status": "ready" if self.recovers else "failed", "incident_id": self.incident,
                         "backup_url": f"http://127.0.0.1:{BACKUP['internet']}", "error": "worker failed"}
        if action == "release":
            self.releases.append((body["incident_id"], self.running))
            self.backup = None
            return 204, None
        raise AssertionError(url)

    def containers(self):
        return ["planb-internet-backup abc"] if self.backup else []


@pytest.fixture
def fake(monkeypatch):
    fake = FakeLab()
    for module in (drill, internet_drill):
        monkeypatch.setattr(module, "serves", fake.serves)
        monkeypatch.setattr(module, "request", fake.request)
        monkeypatch.setattr(module, "backup_containers", fake.containers)
    monkeypatch.setattr(deploy, "start_primaries", lambda *services: fake.primaries.update(services))
    monkeypatch.setattr(lab, "heartbeat", lambda name: True)
    return fake


def run(fake, tmp_path, error=None):
    path = tmp_path / "trace.jsonl"
    if error:
        with pytest.raises(internet_drill.DrillError, match=error):
            drill.drill(internet_drill.Trace(path), fake)
    else:
        drill.drill(internet_drill.Trace(path), fake)
    return [json.loads(line)["event"] for line in path.read_text(encoding="utf-8").splitlines()]


def assert_restored(fake):
    assert fake.primaries == set(PRIMARY)
    assert fake.backup is None
    # Control must be off before the backup is released behind their back.
    assert fake.releases and all(release == (ID, False) for release in fake.releases)


def test_client_fails_over_and_returns_through_control(fake, tmp_path):
    assert run(fake, tmp_path) == [
        "control_ready", "primary_stopped", "incident_accepted", "controller_result", "client_on_backup",
        "primary_restored", "return_eligible", "return_approved", "capacity_released", "client",
        "other_services", "passed"]
    assert fake.primaries == set(PRIMARY) and fake.backup is None
    # Success must come from the Controller's own release, never from the cleanup path.
    assert fake.releases == []


def test_failed_recovery_restores_the_lab(fake, tmp_path):
    fake.recovers = False
    assert run(fake, tmp_path, "worker failed")[-2:] == ["failed", "cleanup_complete"]
    assert_restored(fake)


def test_incident_for_another_service_fails_the_drill(fake, tmp_path):
    fake.extra_incident = "voice"
    assert "passed" not in run(fake, tmp_path, "incident for voice")
    assert_restored(fake)


def test_failed_return_restores_the_lab(fake, tmp_path):
    fake.rearm_status = 503
    assert "passed" not in run(fake, tmp_path, "approved return failed with 503")
    assert_restored(fake)


def test_leftover_reservation_fails_the_drill(fake, tmp_path):
    fake.leaks_reservation = True
    assert "passed" not in run(fake, tmp_path, "still reserved")


def test_existing_backup_blocks_the_drill(fake, tmp_path):
    fake.backup = "another incident"
    assert run(fake, tmp_path, "already exists") == []
    assert fake.releases == [] and fake.primaries == set(PRIMARY)


def test_control_refuses_busy_ports(tmp_path, monkeypatch):
    monkeypatch.setattr(control, "accepts", lambda address, port: port == 8001)
    with pytest.raises(lab.LabError, match="8001"):
        control.Control(tmp_path).__enter__()


def test_control_reports_a_program_that_exits(tmp_path, monkeypatch):
    monkeypatch.setattr(control, "accepts", lambda address, port: False)
    monkeypatch.setattr(control, "request", lambda url: (None, None))
    runner = control.Control(tmp_path)
    with pytest.raises(lab.LabError, match="orchestrator.api did not start"):
        runner.__enter__()
    assert runner.processes == []
