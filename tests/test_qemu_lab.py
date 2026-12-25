import json
import re
import socket
import threading
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from qemu_lab import heartbeat, lab


def test_start_reaps_own_process_when_qmp_handshake_fails(monkeypatch, tmp_path):
    (tmp_path / "disk.qcow2").touch()
    monkeypatch.setattr(lab, "guest_dir", lambda name: tmp_path)
    monkeypatch.setattr(lab, "busy_ports", lambda name: [])
    monkeypatch.setattr(lab, "qemu_command", lambda *args: ["fake-qemu"])
    running = Mock(side_effect=[False, lab.LabError("QMP handshake failed")])
    monkeypatch.setattr(lab, "running", running)
    child = Mock()
    child.poll.return_value = None
    monkeypatch.setattr(lab.subprocess, "Popen", Mock(return_value=child))

    with pytest.raises(lab.LabError, match="QMP handshake failed"):
        lab.start("ramses")

    child.kill.assert_called_once_with()
    child.wait.assert_called_once_with()


@pytest.fixture(autouse=True)
def isolated_lab(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANB_LAB_DIR", str(tmp_path / "lab"))
    monkeypatch.setenv("PLANB_ACCEL", "tcg")
    monkeypatch.setattr(lab, "tool", lambda name: name)
    monkeypatch.setattr(lab, "ssh_key", lambda: tmp_path / "id_ed25519")


@pytest.fixture
def fake_qemu(monkeypatch):
    """A QMP server that answers for the VM name it is given."""
    servers = []

    def serve(guest, vm_name, exit_on=None):
        server = socket.create_server(("127.0.0.1", 0))
        servers.append(server)
        monkeypatch.setitem(lab.GUESTS[guest], "qmp_port", server.getsockname()[1])
        received = []

        def answer():
            while True:
                try:
                    client, _ = server.accept()
                except OSError:
                    return
                with client, client.makefile("rwb") as stream:
                    stream.write(b'{"QMP": {}}\n')
                    stream.flush()
                    for line in stream:
                        command = json.loads(line)["execute"]
                        received.append(command)
                        if command == exit_on:
                            server.close()
                            break
                        value = {"name": vm_name} if command == "query-name" else {}
                        stream.write(b'{"event": "NOISE"}\n' + json.dumps({"return": value}).encode() + b"\n")
                        stream.flush()

        threading.Thread(target=answer, daemon=True).start()
        return received

    yield serve
    for server in servers:
        server.close()


def test_guests_share_no_host_port_address_or_disk():
    ports = [port for name in lab.GUESTS for port in [*lab.port_forwards(name), lab.GUESTS[name]["qmp_port"]]]
    assert len(ports) == len(set(ports))
    for key in ("mac", "subnet", "address"):
        assert len({guest[key] for guest in lab.GUESTS.values()}) == len(lab.GUESTS)
    assert lab.guest_dir("ramses") != lab.guest_dir("backup")


def test_backup_meets_the_contract_size():
    assert lab.GUESTS["backup"]["vcpus"] >= 4
    assert lab.GUESTS["backup"]["ram_mib"] >= 3072


@pytest.mark.parametrize("name", lab.GUESTS)
def test_every_listener_is_loopback_only(name):
    command = lab.qemu_command(name)
    netdev = command[command.index("-netdev") + 1]
    forwards = [part for part in netdev.split(",") if part.startswith("hostfwd=")]
    assert forwards and all(part.startswith("hostfwd=tcp:127.0.0.1:") for part in forwards)
    assert command[command.index("-qmp") + 1].startswith("tcp:127.0.0.1:")


def test_size_overrides_reach_qemu():
    command = lab.qemu_command("ramses", vcpus=2, ram_mib=1024)
    assert command[command.index("-smp") + 1] == "2"
    assert command[command.index("-m") + 1] == "1024"


def test_user_data_allows_only_key_login():
    text = lab.user_data("ramses", "ssh-ed25519 KEY")
    assert text.startswith("#cloud-config\n")
    data = yaml.safe_load(text)
    assert data["ssh_pwauth"] is False
    assert data["users"][0]["lock_passwd"] is True
    assert data["users"][0]["ssh_authorized_keys"] == ["ssh-ed25519 KEY"]


def test_fetch_rejects_an_unverified_image(tmp_path):
    image = tmp_path / "wrong.qcow2"
    image.write_bytes(b"wrong")
    with pytest.raises(lab.LabError, match="checksum"):
        lab.fetch(image)
    assert not list(lab.lab_dir().iterdir())


def test_create_refuses_to_overwrite_a_disk():
    lab.guest_dir("ramses").mkdir(parents=True)
    disk = lab.guest_dir("ramses") / "disk.qcow2"
    disk.write_bytes(b"data")
    with pytest.raises(lab.LabError, match="already exists"):
        lab.create("ramses")
    assert disk.read_bytes() == b"data"


def test_start_reports_a_port_conflict(monkeypatch):
    lab.guest_dir("ramses").mkdir(parents=True)
    (lab.guest_dir("ramses") / "disk.qcow2").touch()
    monkeypatch.setattr(lab, "running", lambda name: False)
    with socket.create_server(("127.0.0.1", 0)) as other:
        port = other.getsockname()[1]
        monkeypatch.setitem(lab.GUESTS["ramses"], "ssh_port", port)
        with pytest.raises(lab.LabError, match=str(port)):
            lab.start("ramses")


def test_running_checks_the_vm_name(fake_qemu):
    fake_qemu("ramses", "planb-ramses")
    assert lab.running("ramses")


def test_stop_never_touches_another_vm(fake_qemu):
    received = fake_qemu("ramses", "someone-else")
    with pytest.raises(lab.LabError, match="Nothing was changed"):
        lab.stop("ramses")
    assert "system_powerdown" not in received


def test_destroy_refuses_a_running_guest(fake_qemu):
    fake_qemu("ramses", "planb-ramses")
    lab.guest_dir("ramses").mkdir(parents=True)
    with pytest.raises(lab.LabError, match="Stop ramses"):
        lab.destroy("ramses")
    assert lab.guest_dir("ramses").exists()


def test_unknown_guest_is_rejected():
    with pytest.raises(SystemExit):
        lab.main(["stop", "other"])


def test_ssh_options_need_no_quoting():
    options = [part for part in lab.ssh_command("ramses") if "=" in part]
    assert not any(character in option for option in options for character in ' "')


def test_forwards_match_the_shared_contract():
    text = (Path(lab.ROOT) / "docs/operations.md").read_text(encoding="utf-8")
    contract = yaml.safe_load(re.search(r"```yaml\n(.*?)```", text, re.S).group(1))
    services = contract["services"].values()
    port_of = lambda url: int(url.rsplit(":", 1)[1])
    assert sorted(lab.GUESTS["ramses"]["forwards"]) == sorted([
        contract["heartbeat_ports"]["ramses"], port_of(contract["primary_fault_url"]),
        *(service["primary_port"] for service in services)])
    assert sorted(lab.GUESTS["backup"]["forwards"]) == sorted([
        contract["heartbeat_ports"]["backup"], port_of(contract["worker_url"]),
        *(service["backup_port"] for service in services)])


def test_control_ports_stay_free_for_the_host():
    used = {port for name in lab.GUESTS for port in lab.port_forwards(name)}
    assert not used & {8000, 8001, 8080}


@pytest.fixture
def agent():
    with heartbeat.create_server("backup", "127.0.0.1", 0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server.server_port
        server.shutdown()


def test_heartbeat_identifies_its_site(agent):
    with urllib.request.urlopen(f"http://127.0.0.1:{agent}/health", timeout=2) as reply:
        assert reply.status == 200
        assert json.load(reply) == {"site_id": "backup"}
    with pytest.raises(urllib.error.HTTPError, match="404"):
        urllib.request.urlopen(f"http://127.0.0.1:{agent}/", timeout=2)


def test_heartbeat_rejects_an_unknown_site():
    with pytest.raises(SystemExit):
        heartbeat.create_server("other", "127.0.0.1", 0)


def test_heartbeat_check_requires_the_right_site(agent, monkeypatch):
    monkeypatch.setitem(lab.HEARTBEAT_PORTS, "backup", agent)
    monkeypatch.setitem(lab.HEARTBEAT_PORTS, "ramses", agent)
    assert lab.heartbeat("backup")
    assert not lab.heartbeat("ramses")


def test_heartbeat_ports_are_forwarded():
    for name, port in heartbeat.PORTS.items():
        assert port in lab.GUESTS[name]["forwards"]


@pytest.mark.parametrize("name", lab.GUESTS)
def test_first_boot_installs_the_agent_without_docker(name):
    data = yaml.safe_load(lab.user_data(name, "KEY"))
    files = {entry["path"]: entry["content"] for entry in data["write_files"]}
    assert f"SITE_ID={name}\n" in files["/etc/planb/heartbeat.env"]
    assert "docker" not in files["/etc/systemd/system/planb-heartbeat.service"].lower()
    assert ["systemctl", "enable", "--now", "planb-heartbeat.service"] in data["runcmd"]


def test_status_reports_a_guest_that_does_not_exist():
    assert lab.status("ramses") == {"vm": "not created", "heartbeat": False}


@pytest.mark.parametrize("force, expected", [(False, "system_powerdown"), (True, "quit")])
def test_stop_sends_the_requested_power_action(fake_qemu, force, expected):
    received = fake_qemu("ramses", "planb-ramses")
    with pytest.raises(lab.LabError, match="did not stop"):
        lab.stop("ramses", timeout=0, force=force)
    assert received == ["qmp_capabilities", "query-name", expected]


def test_forced_stop_never_touches_another_vm(fake_qemu):
    received = fake_qemu("ramses", "someone-else")
    with pytest.raises(lab.LabError, match="Nothing was changed"):
        lab.stop("ramses", force=True)
    assert "quit" not in received


def test_forced_stop_succeeds_when_qemu_exits_without_replying(fake_qemu):
    received = fake_qemu("ramses", "planb-ramses", exit_on="quit")
    assert lab.stop("ramses", timeout=15, force=True)
    assert received[-1] == "quit"


def test_control_failure_is_reported_as_a_lab_error(fake_qemu):
    fake_qemu("ramses", "planb-ramses", exit_on="query-name")
    with pytest.raises(lab.LabError, match="did not answer correctly"):
        lab.running("ramses")
