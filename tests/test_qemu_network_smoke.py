import subprocess
import sys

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
