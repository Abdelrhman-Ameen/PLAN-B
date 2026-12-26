"""Provision and run the two PLAN B guests: python -m qemu_lab.lab --help"""
import argparse
import base64
import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import yaml

from qemu_lab.heartbeat import PORTS as HEARTBEAT_PORTS
from qemu_lab.qmp import QMP, QMPError

ROOT = Path(__file__).resolve().parents[1]
CONFIG = yaml.safe_load(Path(__file__).with_name("guests.yaml").read_text(encoding="utf-8"))
GUESTS = CONFIG["guests"]
USER = "planb"
# Everything the Docker track needs, from Debian's own repositories.
PACKAGES = [
    "docker.io", "docker-cli", "docker-compose", "docker-buildx", "curl",
    "python3-fastapi", "python3-uvicorn", "python3-pydantic", "python3-requests", "python3-yaml",
]


class LabError(RuntimeError):
    pass


def lab_dir():
    return Path(os.environ.get("PLANB_LAB_DIR", ROOT / ".lab")).resolve()


@contextmanager
def exclusive():
    """Allow one drill or Control run at a time. The system frees the lock if the program dies."""
    path = lab_dir() / "lab.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise LabError("Another drill or Control is already running in this lab. Wait for it to finish.") from exc
        yield


def guest_dir(name):
    return lab_dir() / name


def tool(name):
    folder = os.environ.get("PLANB_QEMU_DIR")
    found = shutil.which(name, path=folder) if folder else shutil.which(name)
    if not found:
        raise LabError(f"{name} not found. Install QEMU, or set PLANB_QEMU_DIR to its folder.")
    return found


def run(*command, **options):
    result = subprocess.run([str(part) for part in command], text=True, capture_output=True, **options)
    if result.returncode:
        raise LabError(f"{Path(command[0]).name} failed: {(result.stderr or result.stdout).strip()}")
    return result.stdout


# Provisioning


def sha512(path):
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha512").hexdigest()


def fetch(image=None):
    """Put the verified base image in the lab folder. Guests never write to it."""
    base = lab_dir() / "base.qcow2"
    expected = CONFIG["image"]["sha512"]
    if base.exists():
        if sha512(base) != expected:
            raise LabError(f"{base} does not match the pinned checksum. Remove it and fetch again.")
        return base
    lab_dir().mkdir(parents=True, exist_ok=True)
    partial = base.with_suffix(".partial")
    if image:
        shutil.copyfile(image, partial)
    else:
        print(f"Downloading {CONFIG['image']['url']}", flush=True)
        with urllib.request.urlopen(CONFIG["image"]["url"], timeout=60) as reply, open(partial, "wb") as target:
            shutil.copyfileobj(reply, target, 1024 * 1024)
    if sha512(partial) != expected:
        partial.unlink()
        raise LabError("The base image does not match the pinned checksum.")
    partial.replace(base)
    return base


def ssh_key():
    key = lab_dir() / "id_ed25519"
    if not key.exists():
        lab_dir().mkdir(parents=True, exist_ok=True)
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "planb-lab", "-f", key)
    return key


def agent_files(name):
    """Heartbeat agent files by their path in the guest."""
    here = Path(__file__).parent
    return {
        "/opt/planb/heartbeat.py": (here / "heartbeat.py").read_text(encoding="utf-8"),
        "/etc/systemd/system/planb-heartbeat.service":
            (here / "planb-heartbeat.service").read_text(encoding="utf-8"),
        "/etc/planb/heartbeat.env": f"SITE_ID={name}\nHEARTBEAT_ADDRESS={GUESTS[name]['address']}\n",
    }


def user_data(name, public_key):
    data = {
        "hostname": f"planb-{name}",
        "users": [{
            "name": USER,
            "shell": "/bin/bash",
            "lock_passwd": True,
            "sudo": "ALL=(ALL) NOPASSWD:ALL",
            "ssh_authorized_keys": [public_key],
        }],
        "ssh_pwauth": False,
        "package_update": True,
        "packages": PACKAGES,
        "write_files": [{"path": path, "content": text} for path, text in agent_files(name).items()],
        "runcmd": [
            ["systemctl", "enable", "--now", "planb-heartbeat.service"],
            ["usermod", "-aG", "docker", USER],
            ["systemctl", "enable", "--now", "docker.service"],
        ],
    }
    return "#cloud-config\n" + yaml.safe_dump(data, sort_keys=False)


def create(name):
    """Create one guest's own disk and first-boot seed."""
    folder = guest_dir(name)
    disk = folder / "disk.qcow2"
    if disk.exists():
        raise LabError(f"{name} already exists. Use 'destroy {name} --yes' first for a clean guest.")
    fetch()
    seed = folder / "seed"
    seed.mkdir(parents=True, exist_ok=True)
    public_key = ssh_key().with_suffix(".pub").read_text(encoding="utf-8").strip()
    files = {
        "user-data": user_data(name, public_key),
        # A new instance ID makes cloud-init run again after a rebuild.
        "meta-data": f"instance-id: planb-{name}-{time.time_ns()}\nlocal-hostname: planb-{name}\n",
    }
    for filename, text in files.items():
        (seed / filename).write_text(text, encoding="utf-8", newline="\n")
    run(tool("qemu-img"), "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", "../base.qcow2",
        disk, f"{GUESTS[name]['disk_gib']}G")


def destroy(name):
    if running(name):
        raise LabError(f"Stop {name} before destroying it.")
    if guest_dir(name).exists():
        shutil.rmtree(guest_dir(name))


# Boot and stop


def accelerator():
    chosen = os.environ.get("PLANB_ACCEL")
    if chosen:
        return chosen
    return "kvm" if os.access("/dev/kvm", os.R_OK | os.W_OK) else "tcg"


def port_forwards(name):
    """Host port to guest port."""
    guest = GUESTS[name]
    return {guest["ssh_port"]: 22, **{port: port for port in guest["forwards"]}}


def qemu_command(name, vcpus=None, ram_mib=None):
    guest = GUESTS[name]
    accel = accelerator()
    forwards = "".join(
        f",hostfwd=tcp:127.0.0.1:{host}-{guest['address']}:{port}"
        for host, port in port_forwards(name).items()
    )
    # Paths are relative to the guest folder, which is QEMU's working directory.
    return [
        tool("qemu-system-x86_64"),
        "-name", f"planb-{name}",
        "-machine", "q35",
        "-accel", "tcg,thread=multi" if accel == "tcg" else accel,
        "-cpu", "host" if accel == "kvm" else "max",
        "-smp", str(vcpus or guest["vcpus"]),
        "-m", str(ram_mib or guest["ram_mib"]),
        "-drive", "file=disk.qcow2,if=virtio,format=qcow2",
        "-drive", "driver=raw,if=virtio,read-only=on,file.driver=vvfat,file.dir=seed,file.label=CIDATA",
        "-netdev", f"user,id=net0,ipv6=off,net={guest['subnet']},dhcpstart={guest['address']}{forwards}",
        "-device", f"virtio-net-pci,netdev=net0,mac={guest['mac']}",
        "-device", "virtio-rng-pci",
        "-qmp", f"tcp:127.0.0.1:{guest['qmp_port']},server=on,wait=off",
        "-serial", "file:serial.log",
        "-display", "none",
    ]


def connect(name):
    """Open the guest's control port, or return None when the guest is off."""
    port = GUESTS[name]["qmp_port"]
    control = None
    try:
        control = QMP(port)
        found = control.execute("query-name").get("name")
    except ConnectionRefusedError:
        return None
    except (OSError, QMPError) as exc:
        if control:
            control.close()
        raise LabError(f"Control port {port} for {name} did not answer correctly: {exc}") from exc
    if found != f"planb-{name}":
        control.close()
        raise LabError(f"Control port {port} belongs to {found!r}, not planb-{name}. Nothing was changed.")
    return control


def running(name):
    control = connect(name)
    if control:
        control.close()
    return control is not None


def busy_ports(name):
    busy = []
    for port in [*port_forwards(name), GUESTS[name]["qmp_port"]]:
        with socket.socket() as probe:
            if os.name == "nt":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                busy.append(port)
    return busy


def start(name, vcpus=None, ram_mib=None):
    folder = guest_dir(name)
    if not (folder / "disk.qcow2").exists():
        raise LabError(f"{name} does not exist yet. Run 'create {name}' first.")
    if running(name):
        return False
    busy = busy_ports(name)
    if busy:
        finder = "netstat -ano" if os.name == "nt" else "ss -ltnp"
        raise LabError(f"Host ports already in use for {name}: {', '.join(map(str, busy))}. "
                       f"Find the program with '{finder}' and stop it.")
    if os.name == "nt":
        detached = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        detached = {"start_new_session": True}
    with open(folder / "qemu.log", "wb") as log:
        process = subprocess.Popen(
            qemu_command(name, vcpus, ram_mib), cwd=folder,
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, **detached,
        )
    deadline = time.monotonic() + 30
    started = False
    try:
        while process.poll() is None and time.monotonic() < deadline:
            if running(name):
                started = True
                return True
            time.sleep(0.25)
    finally:
        # A failed QMP handshake can raise before the startup deadline.
        # Clean up only the process this invocation launched.
        if not started:
            if process.poll() is None:
                process.kill()
            process.wait()
    detail = (folder / "qemu.log").read_text(encoding="utf-8", errors="replace").strip()
    raise LabError(f"{name} did not start. {detail}")


def stop(name, timeout=180, force=False):
    """Shut the guest down, or cut its power with force, and wait until QEMU has exited."""
    control = connect(name)
    if control is None:
        return False
    with control:
        try:
            control.execute("quit" if force else "system_powerdown")
        except (OSError, QMPError) as exc:
            # QEMU may exit before it replies to quit. The loop below confirms the exit.
            if not force:
                raise LabError(f"Could not ask {name} to shut down: {exc}") from exc
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if not running(name):
                return True
        except LabError:
            pass  # QEMU can drop the connection while it exits.
        time.sleep(0.5)
    raise LabError(f"{name} did not stop within {timeout} seconds. Use 'stop {name} --force' to cut its power.")


def heartbeat(name):
    """Return True only for a valid reply with this guest's own site ID."""
    port = HEARTBEAT_PORTS[name]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as reply:
            return json.load(reply) == {"site_id": name}
    except (OSError, ValueError, http.client.HTTPException):
        return False


def status(name):
    if not (guest_dir(name) / "disk.qcow2").exists():
        return {"vm": "not created", "heartbeat": False}
    control = connect(name)
    if control is None:
        return {"vm": "off", "heartbeat": False}
    with control:
        try:
            state = control.execute("query-status")["status"]
        except (OSError, QMPError) as exc:
            raise LabError(f"Could not read the state of {name}: {exc}") from exc
    return {"vm": state, "heartbeat": heartbeat(name)}


# Guest access


def ssh_command(name, *command):
    return [
        "ssh", "-i", str(ssh_key()), "-p", str(GUESTS[name]["ssh_port"]),
        "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=10",
        "-o", "StrictHostKeyChecking=accept-new", "-o", "LogLevel=ERROR",
        # Relative to the guest folder, so paths with spaces need no quoting.
        "-o", "UserKnownHostsFile=known_hosts",
        f"{USER}@127.0.0.1", *command,
    ]


def ssh(name, *command, **options):
    if not guest_dir(name).exists():
        raise LabError(f"{name} does not exist yet. Run 'create {name}' first.")
    return subprocess.run(ssh_command(name, *command), cwd=guest_dir(name), **options)


def wait_ready(name, timeout=2400):
    """Wait for SSH, then for first-boot setup to finish."""
    deadline = time.monotonic() + timeout
    detail = ""
    while time.monotonic() < deadline:
        if not running(name):
            raise LabError(f"{name} is not running.")
        state = {}
        try:
            result = ssh(name, "cloud-init", "status", "--format", "json",
                         text=True, capture_output=True, timeout=60)
            detail = result.stderr.strip()
            state = json.loads(result.stdout)
        except (subprocess.TimeoutExpired, ValueError):
            pass  # SSH is not up yet.
        if state.get("status") == "error" or state.get("errors"):
            raise LabError(f"First-boot setup failed on {name}: {state.get('errors')}")
        if state.get("status") == "done":
            return
        time.sleep(3)
    raise LabError(f"{name} was not ready within {timeout} seconds. "
                   f"See {guest_dir(name) / 'serial.log'}. {detail}".rstrip())


def install_agent(name):
    """Install or update the heartbeat agent on a guest that already exists."""
    steps = ["set -e"]
    for path, text in agent_files(name).items():
        code = base64.b64encode(text.encode()).decode()
        steps.append(f"sudo mkdir -p {path.rsplit('/', 1)[0]}")
        steps.append(f"echo {code} | base64 -d | sudo tee {path} > /dev/null")
    steps += ["sudo systemctl daemon-reload", "sudo systemctl enable planb-heartbeat.service",
              "sudo systemctl restart planb-heartbeat.service"]
    result = ssh(name, "; ".join(steps), text=True, capture_output=True)
    if result.returncode:
        raise LabError(f"Could not install the heartbeat on {name}: {result.stderr.strip()}")
    deadline = time.monotonic() + 30
    while not heartbeat(name):
        if time.monotonic() > deadline:
            raise LabError(f"The heartbeat on {name} did not answer. "
                           f"Run 'ssh {name} sudo journalctl -u planb-heartbeat'.")
        time.sleep(0.5)


def build_parser():
    parser = argparse.ArgumentParser(prog="python -m qemu_lab.lab", description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("fetch", help="download and verify the base image").add_argument(
        "--image", help="use an already downloaded copy")

    def add(action, text, many=True):
        command = commands.add_parser(action, help=text)
        if many:
            command.add_argument("guests", nargs="+", choices=list(GUESTS), metavar="guest")
        else:
            command.add_argument("guest", choices=list(GUESTS))
        return command

    add("create", "create a guest disk and first-boot seed")
    command = add("start", "boot guests")
    command.add_argument("--vcpus", type=int)
    command.add_argument("--ram-mib", type=int)
    add("wait", "wait until guests finish first-boot setup").add_argument("--timeout", type=int, default=2400)
    command = add("stop", "shut guests down")
    command.add_argument("--timeout", type=int, default=180)
    command.add_argument("--force", action="store_true", help="cut the power, as in a sudden outage")
    add("status", "show VM and heartbeat state")
    add("install-agent", "install or update the heartbeat on running guests")
    add("destroy", "delete guest disks").add_argument("--yes", action="store_true", required=True)
    add("ssh", "open a shell or run a command", many=False).add_argument("command", nargs=argparse.REMAINDER)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.action == "fetch":
            print(f"Verified {fetch(args.image)}")
            return 0
        if args.action == "ssh":
            return ssh(args.guest, *args.command).returncode
        for name in args.guests:
            if args.action == "create":
                create(name)
                print(f"{name}: created")
            elif args.action == "start":
                print(f"{name}: {'started' if start(name, args.vcpus, args.ram_mib) else 'already running'}")
            elif args.action == "wait":
                wait_ready(name, args.timeout)
                print(f"{name}: ready")
            elif args.action == "stop":
                print(f"{name}: {'stopped' if stop(name, args.timeout, args.force) else 'already off'}")
            elif args.action == "status":
                state = status(name)
                print(f"{name}: vm {state['vm']}, heartbeat {'ok' if state['heartbeat'] else 'no answer'}")
            elif args.action == "install-agent":
                install_agent(name)
                print(f"{name}: heartbeat ok")
            elif args.action == "destroy":
                destroy(name)
                print(f"{name}: destroyed")
    except LabError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
