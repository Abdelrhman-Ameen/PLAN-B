import pytest

pytest.importorskip("qemu_lab", reason="Voice integration tests use the assembled QEMU lab checkout")

import docker_smoke as smoke

MONITOR = "http://127.0.0.1:8001"
INCIDENT = "voice-incident"


class ReturnState:
    def __init__(self, responses, *, cleared=False, reserved=0, containers=()):
        self.responses = iter(responses)
        self.posts = []
        self.cleared = cleared
        self.reserved = reserved
        self.containers = containers
        self.incident_id = INCIDENT
        self.verified = True
        self.client_role = "primary"
        self.cleared_status = "primary"

    def request(self, url, *, method="GET", timeout):
        if method == "POST":
            assert url == smoke.GATEWAY + "/rearm/voice"
            status, self.cleared = next(self.responses)
            self.posts.append(status)
            return status, None
        assert url == smoke.CLIENT
        return 200, {"service_id": "voice", "role": self.client_role}

    def get(self, url):
        incident_id = None if self.cleared else self.incident_id
        return {
            smoke.CONTROL + "/services/voice": {
                "incident_id": incident_id, "status": self.cleared_status if self.cleared else "ready",
            },
            MONITOR + "/services/voice": {
                "incident_id": incident_id, "return_eligible": not self.cleared,
            },
            smoke.GATEWAY + "/routes/voice": {
                "incident_id": incident_id, "verified": self.verified, "role": "primary",
            },
            smoke.CONTROL + "/budget": {
                "reserved": {"cpu": self.reserved, "ram_mib": 0}, "queue": [],
            },
        }[url]

    def install(self, monkeypatch):
        monkeypatch.setattr(smoke, "request", self.request)
        monkeypatch.setattr(smoke, "get", self.get)
        monkeypatch.setattr(smoke, "backup_containers", lambda: self.containers)
        monkeypatch.setattr(smoke, "serves", lambda *_: False)
        monkeypatch.setattr(smoke.time, "sleep", lambda _: None)


def test_rearm_accepts_conflict_after_reset_finishes(monkeypatch, tmp_path):
    state = ReturnState([(503, False), (409, True)])
    state.install(monkeypatch)
    trace = smoke.Trace(tmp_path / "voice.jsonl")

    smoke.rearm(trace, MONITOR, INCIDENT)

    assert state.posts == [503, 409]
    assert "reset_confirmed" in trace.path.read_text()


@pytest.mark.parametrize("status", [None, 503, 409])
def test_rearm_does_not_retry_if_reset_already_finished(monkeypatch, tmp_path, status):
    state = ReturnState([(status, True)])
    state.install(monkeypatch)

    smoke.rearm(smoke.Trace(tmp_path / "voice.jsonl"), MONITOR, INCIDENT)

    assert state.posts == [status]


@pytest.mark.parametrize(("reserved", "containers"), [(1, ()), (0, ("planb-voice-backup id",))])
def test_rearm_does_not_accept_incomplete_cleanup(monkeypatch, tmp_path, reserved, containers):
    state = ReturnState([(409, True)], reserved=reserved, containers=containers)
    state.install(monkeypatch)
    monkeypatch.setattr(smoke, "wait_until", lambda check, message, _: smoke.require(check(), message))

    with pytest.raises(smoke.DrillError, match="Could not confirm Voice reset"):
        smoke.rearm(smoke.Trace(tmp_path / "voice.jsonl"), MONITOR, INCIDENT)

    assert state.posts == [409]


def test_reset_finishes_during_retry_delay(monkeypatch, tmp_path):
    state = ReturnState([(503, False)])
    state.install(monkeypatch)
    monkeypatch.setattr(smoke.time, "sleep", lambda _: setattr(state, "cleared", True))
    smoke.rearm(smoke.Trace(tmp_path / "voice.jsonl"), MONITOR, INCIDENT)
    assert state.posts == [503]


def test_rearm_does_not_retry_a_new_incident(monkeypatch, tmp_path):
    state = ReturnState([(503, False)])
    state.install(monkeypatch)
    monkeypatch.setattr(smoke.time, "sleep", lambda _: setattr(state, "incident_id", "new-incident"))
    with pytest.raises(smoke.DrillError, match="Voice incident changed"):
        smoke.rearm(smoke.Trace(tmp_path / "voice.jsonl"), MONITOR, INCIDENT)
    assert state.posts == [503]


@pytest.mark.parametrize("field, value", [
    ("cleared_status", "failed"),
    ("verified", False),
    ("client_role", "backup"),
])
def test_rearm_requires_verified_primary(monkeypatch, tmp_path, field, value):
    state = ReturnState([(409, True)])
    setattr(state, field, value)
    state.install(monkeypatch)
    monkeypatch.setattr(smoke, "wait_until", lambda check, message, _: smoke.require(check(), message))
    with pytest.raises(smoke.DrillError, match="Could not confirm Voice reset"):
        smoke.rearm(smoke.Trace(tmp_path / "voice.jsonl"), MONITOR, INCIDENT)
    assert state.posts == [409]
