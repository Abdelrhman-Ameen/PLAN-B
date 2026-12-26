import pytest

pytest.importorskip("qemu_lab", reason="Voice integration tests use the assembled QEMU lab checkout")

from tests.integration import docker_smoke as smoke

MONITOR = "http://127.0.0.1:8001"
INCIDENT = "voice-incident"


class ReturnState:
    def __init__(self, responses, *, cleared=False, reserved=0, containers=()):
        self.responses = iter(responses)
        self.posts = []
        self.cleared = cleared
        self.reserved = reserved
        self.containers = containers

    def request(self, url, *, method="GET", timeout):
        if method == "POST":
            assert url == smoke.GATEWAY + "/rearm/voice"
            status, self.cleared = next(self.responses)
            self.posts.append(status)
            return status, None
        assert url == smoke.CLIENT
        return 200, {"service_id": "voice", "role": "primary"}

    def get(self, url):
        incident_id = None if self.cleared else INCIDENT
        return {
            smoke.CONTROL + "/services/voice": {
                "incident_id": incident_id, "status": "primary" if self.cleared else "ready",
            },
            MONITOR + "/services/voice": {
                "incident_id": incident_id, "return_eligible": not self.cleared,
            },
            smoke.GATEWAY + "/routes/voice": {
                "incident_id": incident_id, "verified": True, "role": "primary",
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


def test_rearm_does_not_retry_after_timeout_if_reset_already_finished(monkeypatch, tmp_path):
    state = ReturnState([(None, True)])
    state.install(monkeypatch)

    smoke.rearm(smoke.Trace(tmp_path / "voice.jsonl"), MONITOR, INCIDENT)

    assert state.posts == [None]


@pytest.mark.parametrize(("reserved", "containers"), [(1, ()), (0, ("planb-voice-backup id",))])
def test_rearm_does_not_accept_incomplete_cleanup(monkeypatch, tmp_path, reserved, containers):
    state = ReturnState([(409, True)], reserved=reserved, containers=containers)
    state.install(monkeypatch)
    monkeypatch.setattr(smoke, "wait_until", lambda check, message, _: smoke.require(check(), message))

    with pytest.raises(smoke.DrillError, match="Could not confirm Voice reset"):
        smoke.rearm(smoke.Trace(tmp_path / "voice.jsonl"), MONITOR, INCIDENT)

    assert state.posts == [409]
