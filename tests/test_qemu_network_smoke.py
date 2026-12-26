import subprocess
import sys
from unittest.mock import Mock

import pytest

from qemu_lab import lab, network_smoke


def test_fixture_stops_ssh_when_readiness_times_out(monkeypatch, tmp_path):
    children = []
    spawn = subprocess.Popen

    def track_child(*args, **kwargs):
        child = spawn(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(lab, "guest_dir", lambda name: tmp_path)
    monkeypatch.setattr(lab, "ssh_command", lambda *args: [sys.executable, "-c", "import sys; sys.stdin.read()"])
    monkeypatch.setattr(network_smoke.subprocess, "Popen", track_child)
    try:
        with pytest.raises(lab.LabError, match="did not become ready"):
            network_smoke.Fixture("ramses", startup_timeout=0.2)
        assert len(children) == 1
        assert children[0].poll() is not None
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=2)


@pytest.fixture
def smoke_calls(monkeypatch):
    calls = []

    class Fixture:
        def __init__(self, name):
            self.name = name
            calls.append(("open", name))

        def close(self):
            calls.append(("close", self.name))

    monkeypatch.setattr(network_smoke, "Fixture", Fixture)
    monkeypatch.setattr(network_smoke, "wrong_answers", lambda name: [])
    monkeypatch.setattr(network_smoke, "lan_address", lambda: None)
    monkeypatch.setattr(network_smoke, "accepts", lambda *args: False)
    monkeypatch.setattr(lab, "heartbeat", lambda name: True)
    monkeypatch.setattr(lab, "stop", lambda name: calls.append(("poweroff", name)))
    monkeypatch.setattr(network_smoke, "set_heartbeat", lambda name, action: calls.append((action, name)))
    return calls


@pytest.mark.parametrize("stop_ramses", [False, True])
def test_smoke_restores_each_guest_left_running(smoke_calls, stop_ramses):
    assert network_smoke.smoke(stop_ramses)
    assert smoke_calls.count(("start", "backup")) == 1
    assert smoke_calls.count(("start", "ramses")) == (0 if stop_ramses else 1)
    assert smoke_calls.index(("close", "backup")) < smoke_calls.index(("start", "backup"))


def test_smoke_fails_if_heartbeat_stays_down_after_restart(monkeypatch, smoke_calls):
    def heartbeat(name):
        return ("start", name) not in smoke_calls

    clock = iter(range(0, 100, 2))
    monkeypatch.setattr(lab, "heartbeat", heartbeat)
    monkeypatch.setattr(network_smoke.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(network_smoke.time, "sleep", lambda _: None)
    assert not network_smoke.smoke()
    assert ("start", "ramses") in smoke_calls
    assert ("start", "backup") in smoke_calls


def test_smoke_restores_agents_even_when_fixture_setup_fails(monkeypatch, smoke_calls):
    fixture = network_smoke.Fixture
    monkeypatch.setattr(
        network_smoke, "Fixture", Mock(side_effect=[fixture("ramses"), lab.LabError("fixture failed")]),
    )
    with pytest.raises(lab.LabError, match="fixture failed"):
        network_smoke.smoke()
    assert smoke_calls[-3:] == [("close", "ramses"), ("start", "ramses"), ("start", "backup")]
