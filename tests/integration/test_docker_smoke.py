"""Run from the assembled lab checkout, which supplies qemu_lab."""
from unittest.mock import Mock

import pytest

pytest.importorskip("qemu_lab", reason="The Voice drill requires the QEMU track")
import docker_smoke as smoke


@pytest.fixture
def reset(monkeypatch):
    state = {
        "incident_id": "voice-1",
        "status": "ready",
        "route": {"incident_id": "voice-1", "role": "primary", "verified": True},
        "client": {"service_id": "voice", "role": "primary"},
        "containers": ["planb-voice-backup id"],
        "reserved": {"cpu": 1, "ram_mib": 512},
    }

    def get(url):
        if url == smoke.CONTROL + "/services/voice":
            return {"status": state["status"], "incident_id": state["incident_id"]}
        if url == smoke.CONTROL + "/budget":
            return {"reserved": state["reserved"], "queue": []}
        if url == smoke.GATEWAY + "/routes/voice":
            return state["route"]
        if url == smoke.CLIENT:
            return state["client"]
        raise AssertionError(url)

    monkeypatch.setattr(smoke, "get", get)
    monkeypatch.setattr(smoke, "backup_containers", lambda: state["containers"])
    monkeypatch.setattr(smoke, "serves", lambda service, role: bool(state["containers"]))
    monkeypatch.setattr(smoke.time, "sleep", lambda seconds: None)
    return state


def complete_reset(state):
    state.update(incident_id=None, status="primary", containers=[], reserved={"cpu": 0, "ram_mib": 0})
    state["route"]["incident_id"] = None


def test_reset_completes_between_503_and_409(reset, monkeypatch):
    replies = []

    def post(url, *, method, timeout):
        assert url == smoke.GATEWAY + "/rearm/voice" and method == "POST"
        if not replies:
            replies.append(503)
            return 503, {"detail": "Controller reset timed out"}
        # Control completes after the active-incident check, before the Gateway handles the retry.
        complete_reset(reset)
        replies.append(409)
        return 409, {"detail": "No active incident"}

    monkeypatch.setattr(smoke, "request", post)
    smoke.rearm(Mock(), "voice-1")
    assert replies == [503, 409]


@pytest.mark.parametrize("status", [None, 503, 409])
def test_already_completed_reset_is_not_retried(reset, monkeypatch, status):
    complete_reset(reset)
    post = Mock(return_value=(status, None))
    monkeypatch.setattr(smoke, "request", post)
    smoke.rearm(Mock(), "voice-1")
    post.assert_called_once()


def test_reset_finishes_during_retry_delay(reset, monkeypatch):
    post = Mock(return_value=(503, None))
    monkeypatch.setattr(smoke, "request", post)
    monkeypatch.setattr(smoke.time, "sleep", lambda seconds: complete_reset(reset))
    smoke.rearm(Mock(), "voice-1")
    post.assert_called_once()


def test_new_incident_is_never_retried(reset, monkeypatch):
    post = Mock(return_value=(503, None))
    monkeypatch.setattr(smoke, "request", post)
    monkeypatch.setattr(smoke.time, "sleep", lambda seconds: reset.update(incident_id="voice-2"))
    with pytest.raises(smoke.DrillError, match="original Voice incident"):
        smoke.rearm(Mock(), "voice-1")
    post.assert_called_once()


@pytest.mark.parametrize("field, value", [
    ("status", "failed"),
    ("route", {"incident_id": None, "role": "primary", "verified": False}),
    ("client", {"service_id": "voice", "role": "backup"}),
    ("containers", ["planb-voice-backup id"]),
    ("reserved", {"cpu": 1, "ram_mib": 512}),
])
def test_incomplete_reset_is_not_counted_as_success(reset, monkeypatch, field, value):
    complete_reset(reset)
    reset[field] = value
    post = Mock(return_value=(409, None))
    monkeypatch.setattr(smoke, "request", post)
    with pytest.raises(smoke.DrillError):
        smoke.rearm(Mock(), "voice-1")
    post.assert_called_once()
