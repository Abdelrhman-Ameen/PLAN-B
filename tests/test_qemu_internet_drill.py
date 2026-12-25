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
        self.backup_probe_fails = False
        self.release_replies = []
        self.release_keeps_container = False

    def serves(self, service, role):
        if role == "primary":
            return service in self.primaries
        return bool(self.backup) and service == "internet" and not self.backup_probe_fails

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
            assert not self.backup or self.backup == body["incident_id"]
            status = self.release_replies.pop(0) if self.release_replies else 204
            if status == 204 and not self.release_keeps_container:
                self.backup = None
            return status, None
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
    assert run.events[-2:] == ["failed", "cleanup_complete"]
    assert fake.primaries == set(PRIMARY) and fake.backup is None
    assert fake.calls[-1] == "release"


def test_failure_after_backup_starts_retries_release_and_confirms_removal(fake, tmp_path, monkeypatch):
    fake.backup_probe_fails = True
    fake.release_replies = [503, None, 204]
    monkeypatch.setattr(drill.time, "sleep", lambda _: None)
    with pytest.raises(drill.DrillError, match="did not return the Internet backup identity"):
        run(tmp_path)
    assert fake.calls.count("release") == 3
    assert fake.backup is None
    assert fake.primaries == set(PRIMARY)
    assert run.events[-2:] == ["failed", "cleanup_complete"]


def test_cleanup_reports_container_remaining_after_release_ack(fake, tmp_path, monkeypatch):
    fake.backup_probe_fails = True
    fake.release_keeps_container = True
    monkeypatch.setattr(drill.time, "sleep", lambda _: None)
    with pytest.raises(drill.DrillError, match="cleanup incomplete:.*backup still exists"):
        run(tmp_path)
    assert fake.calls.count("release") == 3
    assert fake.backup
    assert fake.primaries == set(PRIMARY)
    assert run.events[-2:] == ["failed", "cleanup_incomplete"]


def test_primary_restore_failure_still_releases_backup(fake, tmp_path, monkeypatch):
    fake.backup_probe_fails = True

    def fail_restore(*services):
        raise lab.LabError("restore unavailable")

    monkeypatch.setattr(deploy, "start_primaries", fail_restore)
    with pytest.raises(drill.DrillError, match="cleanup incomplete: primary restoration failed"):
        run(tmp_path)
    assert fake.calls.count("release") == 1
    assert fake.backup is None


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
