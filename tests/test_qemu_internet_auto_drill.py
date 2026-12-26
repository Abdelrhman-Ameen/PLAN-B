import json
import subprocess
import threading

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
        self.refusals = 0
        self.leaks_reservation = False
        self.extra_incident = None
        self.monitor_lost_when = lambda: False
        self.controller_lost = False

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
        if port == "8001" and self.monitor_lost_when() or port == "8000" and self.controller_lost:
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
            if self.refusals:
                self.refusals -= 1
                return 409, {"detail": "retry when ready"}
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
            if self.backup and body["incident_id"] != self.backup:
                return 409, None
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


def test_losing_the_monitor_after_the_backup_starts_still_releases_it(fake, tmp_path):
    fake.monitor_lost_when = lambda: fake.backup is not None
    events = run(fake, tmp_path, "8001/services/voice")
    assert "controller_result" in events and events[-1] == "cleanup_complete"
    assert_restored(fake)


def test_backup_with_an_unknown_incident_is_reported_and_kept(fake, tmp_path, monkeypatch):
    monkeypatch.setattr(internet_drill.time, "sleep", lambda seconds: None)
    request = fake.request

    def stop_then_lose_control(url, *args, **kwargs):
        reply = request(url, *args, **kwargs)
        if url.endswith("/lab/stop/internet"):
            fake.backup, fake.controller_lost, fake.monitor_lost_when = ID, True, lambda: True
        return reply

    for module in (drill, internet_drill):
        monkeypatch.setattr(module, "request", stop_then_lose_control)
    monkeypatch.setattr(drill, "monitored", lambda *_: drill.require(False, "Monitor lost"))
    monkeypatch.setattr(drill, "wait_until", lambda check, message, timeout: drill.require(check(), message))
    events = run(fake, tmp_path, "cleanup incomplete: the incident ID is unknown; .*409")
    assert events[-1] == "cleanup_incomplete" and fake.backup == ID and fake.releases == []
    assert fake.primaries == set(PRIMARY)


def test_unknown_incident_without_a_backup_is_a_complete_cleanup(fake, tmp_path, monkeypatch):
    fake.controller_lost, fake.monitor_lost_when = False, lambda: fake.incident is not None
    monkeypatch.setattr(drill.IncidentRecord, "observe", lambda self: None)
    monkeypatch.setattr(drill, "wait_until", lambda check, message, timeout: drill.require(check(), message))
    assert run(fake, tmp_path, "did not report the outage")[-1] == "cleanup_complete"
    assert fake.primaries == set(PRIMARY) and len(fake.releases) == 1 and fake.releases[0][0] != ID


def test_first_incident_is_kept(monkeypatch):
    answers = iter(["first", "second"])
    monkeypatch.setattr(drill, "request", lambda url, timeout: (200, {"incident_id": next(answers)}))
    record = drill.IncidentRecord()
    record.observe()
    assert record.observe()["incident_id"] == "first"


def test_refused_return_is_retried_and_recorded(fake, tmp_path, monkeypatch):
    monkeypatch.setattr(drill.time, "sleep", lambda seconds: None)
    fake.refusals = 1
    events = run(fake, tmp_path)
    assert events.count("return_refused") == 1 and events[-1] == "passed"
    assert fake.releases == []


def test_return_refused_three_times_restores_the_lab(fake, tmp_path, monkeypatch):
    monkeypatch.setattr(drill.time, "sleep", lambda seconds: None)
    fake.refusals = 3
    events = run(fake, tmp_path, "approved return failed with 409")
    assert events.count("return_refused") == 3 and events[-1] == "cleanup_complete"
    assert_restored(fake)


def test_leftover_reservation_fails_the_drill(fake, tmp_path):
    fake.leaks_reservation = True
    assert "passed" not in run(fake, tmp_path, "still reserved")


def test_existing_backup_blocks_the_drill(fake, tmp_path):
    fake.backup = "another incident"
    assert run(fake, tmp_path, "already exists") == []
    assert fake.releases == [] and fake.primaries == set(PRIMARY)


def test_each_run_gets_its_own_control_folder(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    for name in ("orchestrator", "monitor", "gateway"):
        (repo / name).mkdir(parents=True)
        (repo / name / "api.py").write_text("")
    (repo / "services.yaml").write_text("")
    for command in (["init", "-q"], ["add", "."],
                    ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"]):
        subprocess.run(["git", *command], cwd=repo, check=True)
    monkeypatch.setattr(lab, "ROOT", repo)
    monkeypatch.setattr(lab, "lab_dir", lambda: tmp_path / "lab")
    first, _ = control.export("HEAD", "HEAD")
    log = first / "monitor.api.log"
    log.write_text("first run")
    second, _ = control.export("HEAD", "HEAD")
    assert second != first and (second / "services.yaml").exists()
    assert log.read_text() == "first run" and (first / "services.yaml").exists()


@pytest.fixture
def commands(tmp_path, monkeypatch):
    """Let main() run without Git, guests or arguments."""
    monkeypatch.setattr(lab, "lab_dir", lambda: tmp_path / "lab")
    monkeypatch.setattr("sys.argv", ["drill"])
    monkeypatch.setattr(drill, "export", lambda *refs: (tmp_path, {}))


def test_only_one_of_two_simultaneous_drills_runs(commands, tmp_path, monkeypatch, capsys):
    # Every port looks free, so only the lock can reject a start.
    monkeypatch.setattr(control, "accepts", lambda address, port: False)
    barrier, refused = threading.Barrier(2), threading.Event()
    traces, results = [], []

    def running(trace, control_run):
        traces.append(trace.path)
        assert refused.wait(10), "Both drills ran at once."

    def start():
        barrier.wait()
        results.append(drill.main())
        if results[-1]:
            refused.set()

    monkeypatch.setattr(drill, "drill", running)
    threads = [threading.Thread(target=start) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert sorted(results) == [0, 1] and len(traces) == 1
    assert "already running" in capsys.readouterr().err
    assert drill.main() == 0  # The lock is free again.
    assert len(set(traces)) == 2 and all(path.exists() for path in traces)


def test_lock_is_held_through_cleanup(commands, fake, monkeypatch):
    fake.recovers = False
    monkeypatch.setattr(drill, "Control", lambda folder: fake)
    clean, held = drill.cleanup, []

    def cleanup(incident):
        with pytest.raises(lab.LabError, match="already running"):
            with lab.exclusive():
                pass
        held.append(True)
        return clean(incident)

    monkeypatch.setattr(drill, "cleanup", cleanup)
    assert drill.main() == 1 and held == [True]
    with lab.exclusive():
        pass


def test_default_traces_never_share_a_path():
    assert len({internet_drill.default_trace("x") for _ in range(50)}) == 50


def test_control_rejects_a_reply_from_another_program(tmp_path, monkeypatch):
    # Our own program exits at once, but something else answers 200 on its port.
    monkeypatch.setattr(control, "accepts", lambda address, port: False)
    monkeypatch.setattr(control, "request", lambda url: (200, {}))
    runner = control.Control(tmp_path)
    with pytest.raises(lab.LabError, match="orchestrator.api did not start"):
        runner.__enter__()
    assert runner.processes == []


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


def run_control(monkeypatch, tmp_path, exit_code, on_sleep):
    class Program:
        def poll(self):
            return exit_code

    class Running:
        processes = [Program()]
        stopped = False

        def __enter__(self):
            return self

        def __exit__(self, *_):
            Running.stopped = True

    monkeypatch.setattr(control, "export", lambda *refs: (tmp_path, {"controller": "a", "monitor": "b"}))
    monkeypatch.setattr(control, "Control", lambda folder: Running())
    monkeypatch.setattr(control.time, "sleep", on_sleep)
    monkeypatch.setattr("sys.argv", ["control"])
    monkeypatch.setattr(lab, "lab_dir", lambda: tmp_path / "lab")
    return control.main(), Running.stopped


def test_ctrl_c_stops_control(tmp_path, monkeypatch, capsys):
    def interrupt(seconds):
        raise KeyboardInterrupt

    assert run_control(monkeypatch, tmp_path, None, interrupt) == (0, True)
    assert "Control is ready" in capsys.readouterr().out


def test_control_ends_when_a_program_stops(tmp_path, monkeypatch, capsys):
    assert run_control(monkeypatch, tmp_path, 1, lambda seconds: None) == (1, True)
    assert "A Control program stopped" in capsys.readouterr().err


def test_control_and_drill_cannot_run_together(tmp_path, monkeypatch, capsys):
    def start_drill(seconds):
        monkeypatch.setattr("sys.argv", ["drill"])
        assert drill.main() == 1
        raise KeyboardInterrupt

    assert run_control(monkeypatch, tmp_path, None, start_drill) == (0, True)
    assert "already running" in capsys.readouterr().err
