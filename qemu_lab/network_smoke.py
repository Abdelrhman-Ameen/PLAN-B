"""Check every host-to-guest port with temporary listeners inside the guests."""
import argparse
import base64
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from queue import Empty, Queue
from threading import Thread

from qemu_lab import lab

# Runs inside the guest and exits when the SSH connection closes.
FIXTURE = '''
import json, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

site, address, ports = sys.argv[1], sys.argv[2], [int(port) for port in sys.argv[3:]]

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"fixture": site, "port": self.server.server_port}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *_):
        pass

for port in ports:
    server = ThreadingHTTPServer((address, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
print("ready", flush=True)
sys.stdin.read()
'''


class Fixture:
    """Listeners on all of one guest's service ports."""

    def __init__(self, name, startup_timeout=20):
        guest = lab.GUESTS[name]
        code = base64.b64encode(FIXTURE.encode()).decode()
        ports = " ".join(map(str, guest["forwards"]))
        script = f"/tmp/planb-fixture-{name}.py"
        self.process = subprocess.Popen(
            lab.ssh_command(name, f"echo {code} | base64 -d > {script} && "
                                  f"exec python3 {script} {name} {guest['address']} {ports}"),
            cwd=lab.guest_dir(name), text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        ready = Queue(maxsize=1)

        def read_ready():
            try:
                ready.put(self.process.stdout.readline().strip())
            except OSError:
                ready.put("")

        reader = Thread(target=read_ready, daemon=True)
        reader.start()
        try:
            reply = ready.get(timeout=startup_timeout)
        except Empty as exc:
            self.process.kill()
            self.process.wait()
            reader.join(timeout=1)
            if not reader.is_alive():
                self.process.communicate()
            raise lab.LabError(f"Test listeners on {name} did not become ready within {startup_timeout} seconds.") from exc
        if reply != "ready":
            error = self.close()
            raise lab.LabError(
                f"Test listeners did not start on {name}. Stop the services using its ports first.\n{error.strip()}")

    def close(self):
        try:
            _, error = self.process.communicate(timeout=15)
            return error
        except (subprocess.TimeoutExpired, OSError, ValueError):
            self.process.kill()
            self.process.wait()
            return "SSH fixture did not close cleanly."


def answer(port, address="127.0.0.1"):
    try:
        with urllib.request.urlopen(f"http://{address}:{port}/", timeout=5) as reply:
            return json.load(reply)
    except (OSError, ValueError, urllib.error.URLError):
        return None


def lan_address():
    """The host's outward-facing address. Connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            return probe.getsockname()[0]
        except OSError:
            return None


def accepts(address, port):
    try:
        socket.create_connection((address, port), timeout=1).close()
        return True
    except OSError:
        return False


def check(label, failures):
    print(f"{'FAIL' if failures else 'PASS'}  {label}{': ' + ', '.join(map(str, failures)) if failures else ''}",
          flush=True)
    return not failures


def wrong_answers(name):
    return [port for port in lab.GUESTS[name]["forwards"] if answer(port) != {"fixture": name, "port": port}]


def set_heartbeat(name, action):
    try:
        result = lab.ssh(name, "sudo", "systemctl", action, "planb-heartbeat.service",
                         capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise lab.LabError(f"Could not {action} the heartbeat on {name}: {exc}") from exc
    if result.returncode:
        raise lab.LabError(f"Could not {action} the heartbeat on {name}: {result.stderr.strip()}")


def restore_heartbeat(name):
    set_heartbeat(name, "start")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if lab.heartbeat(name):
            return
        time.sleep(0.25)
    raise lab.LabError(f"Heartbeat on {name} did not answer with its site ID after restart.")


def smoke(stop_ramses=False):
    fixtures, paused, passed = [], [], []
    ramses_stopped = False
    try:
        for name in lab.GUESTS:
            if not lab.heartbeat(name):
                raise lab.LabError(f"Start the heartbeat on {name} before running the smoke test.")
            # Restoration is needed even if SSH loses the response to a stop.
            paused.append(name)
            set_heartbeat(name, "stop")
            fixtures.append(Fixture(name))
        for name in lab.GUESTS:
            ports = lab.GUESTS[name]["forwards"]
            passed.append(check(f"{name}: {len(ports)} ports reach the right guest", wrong_answers(name)))
        address = lan_address()
        if address and not address.startswith("127."):
            ports = [port for name in lab.GUESTS
                     for port in [*lab.port_forwards(name), lab.GUESTS[name]["qmp_port"]]]
            passed.append(check("ports are closed on the host's network address",
                                [port for port in ports if accepts(address, port)]))
        else:
            print("SKIP  the host has no network address to check")
        if stop_ramses:
            lab.stop("ramses")
            ramses_stopped = True
            passed.append(check("ramses ports are gone after only ramses stops",
                                [port for port in lab.port_forwards("ramses") if accepts("127.0.0.1", port)]))
            passed.append(check("backup ports still answer", wrong_answers("backup")))
    finally:
        for fixture in fixtures:
            try:
                fixture.close()
            except OSError as exc:
                passed.append(check("close SSH fixture", [str(exc)]))
        for name in paused:
            if name == "ramses" and ramses_stopped:
                continue
            try:
                restore_heartbeat(name)
            except (lab.LabError, OSError) as exc:
                passed.append(check(f"{name}: heartbeat restored", [str(exc)]))
            else:
                passed.append(check(f"{name}: heartbeat restored", []))
    return all(passed)


def main():
    parser = argparse.ArgumentParser(prog="python -m qemu_lab.network_smoke", description=__doc__)
    parser.add_argument("--stop-ramses", action="store_true",
                        help="also stop the ramses guest and check that only its ports disappear")
    try:
        return 0 if smoke(parser.parse_args().stop_ramses) else 1
    except lab.LabError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
