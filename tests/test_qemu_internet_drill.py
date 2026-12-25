import json

import pytest
import yaml

from qemu_lab import deploy, internet_drill as drill, lab
from qemu_lab.services import BACKUP, PRIMARY


class FakeLab:
    """In-memory primaries and worker."""

    def __init__(self):
        self.primaries = set(PRIMARY)
        self.backup = None
        self.calls = []
        self.recover_status = "ready"
        self.stop_also = None

    def serves(self, service, role):
        return service in self.primaries if role == "primary" else bool(self.backup) and service == "internet"

    def request(self, url, body=None, method="GET", timeout=1):
        action = url.rsplit(":", 1)[1].split("/", 1)[1]
        self.calls.append(action)
        if action == "lab/stop/internet":
            self.primaries -= {"internet", self.stop_also}
            return 204, None
        if action == "recover":
            if self.recover_status != "ready":
                return 200, {"incident_id": body["incident_id"], "status": "failed", "error": "health timeout"}
            self.backup = body["incident_id"]
            return 200, {"incident_id": body["incident_id"], "status": "ready",
                         "backup_url": f"http://127.0.0.1:{BACKUP['internet']}"}
        if action == "release":
            self.backup = None
            return 204, None
        raise AssertionError(url)

    def containers(self):
        return ["planb-internet-backup abc"] if self.backup else []


@pytest.fixture
def fake(monkeypatch):
    fake = FakeLab()
    monkeypatch.setattr(drill, "serves", fake.serves)
    monkeypatch.setattr(drill, "request", fake.request)
    monkeypatch.setattr(drill, "backup_containers", fake.containers)
    monkeypatch.setattr(deploy, "start_primaries", lambda *services: fake.primaries.update(services))
    monkeypatch.setattr(lab, "heartbeat", lambda name: True)
    return fake


def run(tmp_path):
    path = tmp_path / "trace.jsonl"
    try:
        drill.drill(drill.Trace(path), interval=0)
    finally:
        events = [json.loads(line)["event"] for line in path.read_text(encoding="utf-8").splitlines()]
        run.events = events
    return events


def test_full_drill_returns_to_the_primary_and_releases_the_backup(fake, tmp_path):
    assert run(tmp_path) == ["ready", "primary_stopped", "worker_result", "backup_serving", "retry_reused_backup",
                             "primary_restored", "backup_released", "other_services", "passed"]
    assert fake.calls == ["lab/stop/internet", "recover", "recover", "release", "release"]


def test_failed_recovery_restores_the_lab(fake, tmp_path):
    fake.recover_status = "failed"
    with pytest.raises(drill.DrillError, match="expected backup"):
        run(tmp_path)
    assert run.events[-1] == "failed"
    assert fake.primaries == set(PRIMARY) and fake.backup is None
    assert fake.calls[-1] == "release"


def test_outage_of_another_service_fails_the_drill(fake, tmp_path):
    fake.stop_also = "voice"
    with pytest.raises(drill.DrillError):
        run(tmp_path)
    assert "passed" not in run.events


def test_drill_refuses_to_start_over_an_existing_backup(fake, tmp_path):
    fake.backup = "another incident"
    with pytest.raises(drill.DrillError, match="already exists"):
        run(tmp_path)
    assert fake.calls == [] and fake.backup == "another incident"


@pytest.mark.parametrize("name, setting", [
    ("ramses", "RAMSES_GUEST_IP=192.168.51.10"), ("backup", "PLANB_GUEST_IP=192.168.52.10")])
def test_units_bind_the_guest_address(name, setting):
    assert f"Environment={setting}" in deploy.unit(name)


def test_slow_override_changes_only_health_check_timing():
    services = yaml.safe_load(deploy.slow_override())["services"]
    assert set(services) == set(PRIMARY)
    assert all(set(service) == {"healthcheck"} and set(service["healthcheck"]) == {"interval", "timeout"}
               for service in services.values())


def test_service_ports_are_forwarded():
    assert set(PRIMARY.values()) <= set(lab.GUESTS["ramses"]["forwards"])
    assert set(BACKUP.values()) <= set(lab.GUESTS["backup"]["forwards"])
