"""Run the Controller, Gateway and Monitor on the host from their Git tracks until Ctrl+C."""
import argparse
import io
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from qemu_lab import lab
from qemu_lab.network_smoke import accepts
from qemu_lab.services import request

CONTROLLER_URL = "http://127.0.0.1:8000"
MONITOR_URL = "http://127.0.0.1:8001"
GATEWAY_URL = "http://127.0.0.1:8080"


def export(controller_ref, monitor_ref):
    """Copy both tracks into one new folder, so they share the Controller's services.yaml.

    Each run gets its own folder, so it cannot change the files or logs of another run.
    """
    parent = lab.lab_dir() / "control"
    parent.mkdir(parents=True, exist_ok=True)
    target = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%dT%H%M%S-"), dir=parent))
    commits = {}
    for name, ref, paths in (("controller", controller_ref, ["orchestrator", "services.yaml"]),
                             ("monitor", monitor_ref, ["monitor", "gateway"])):
        result = subprocess.run(["git", "archive", "--format=tar", ref, *paths], cwd=lab.ROOT, capture_output=True)
        if result.returncode:
            raise lab.LabError(f"Could not read {ref}: {result.stderr.decode(errors='replace').strip()}")
        with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
            archive.extractall(target, filter="data")
        commits[name] = lab.run("git", "rev-parse", "--short", f"{ref}^{{commit}}", cwd=lab.ROOT).strip()
    return target, commits


class Control:
    """The three host processes. Leaving the context stops only these processes."""

    def __init__(self, folder):
        self.folder = folder
        self.processes = []

    def __enter__(self):
        busy = [port for port in (8000, 8001, 8080) if accepts("127.0.0.1", port)]
        if busy:
            raise lab.LabError(f"Stop the program using port {', '.join(map(str, busy))} first.")
        try:
            # The Controller starts first, so the others find it.
            self.launch("orchestrator.api", f"{CONTROLLER_URL}/budget")
            self.launch("gateway.api", f"{GATEWAY_URL}/health")
            self.launch("monitor.api", f"{MONITOR_URL}/health")
        except BaseException:
            self.stop()
            raise
        return self

    def launch(self, module, url):
        path = self.folder / f"{module}.log"
        with open(path, "wb") as log:
            process = subprocess.Popen([sys.executable, "-m", module], cwd=self.folder,
                                       stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        self.processes.append(process)
        deadline = time.monotonic() + 30
        # A reply alone could come from another program on this port. Uvicorn logs this line only after
        # it has bound the port itself.
        while b"Uvicorn running on" not in path.read_bytes() or request(url)[0] != 200:
            if process.poll() is not None or time.monotonic() > deadline:
                raise lab.LabError(f"{module} did not start. See {path}")
            time.sleep(0.25)

    def stop(self):
        # Stop the Monitor first, so it cannot report the shutdown as a new outage.
        while self.processes:
            process = self.processes.pop()
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def __exit__(self, *_):
        self.stop()


def add_refs(parser):
    parser.add_argument("--controller-ref", default="origin/orchestrator", help="default: %(default)s")
    parser.add_argument("--monitor-ref", default="origin/main", help="Monitor and Gateway; default: %(default)s")


def main():
    parser = argparse.ArgumentParser(prog="python -m qemu_lab.control", description=__doc__)
    add_refs(parser)
    args = parser.parse_args()
    try:
        with lab.exclusive():
            folder, commits = export(args.controller_ref, args.monitor_ref)
            with Control(folder) as control:
                print(f"Control is ready (controller {commits['controller']}, monitor {commits['monitor']}). "
                      f"Logs: {folder}. Press Ctrl+C to stop.", flush=True)
                while True:
                    time.sleep(0.5)
                    if any(process.poll() is not None for process in control.processes):
                        raise lab.LabError(f"A Control program stopped. See the logs in {folder}")
    except KeyboardInterrupt:
        print("Control stopped.")
    except lab.LabError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
