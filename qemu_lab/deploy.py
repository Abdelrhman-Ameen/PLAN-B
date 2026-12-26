"""Copy the Docker track into the guests and start its services."""
import argparse
import base64
import subprocess
import sys
import time

import yaml

from qemu_lab import lab
from qemu_lab.services import PRIMARY as PRIMARIES, serves

APP = "/opt/planb/app"
PATHS = ["compose.yaml", "demo", "docker_worker"]
IMAGE = "planb/demo:v1"
SERVICES = {
    "ramses": ("planb-fault-adapter", "docker_worker.fault_adapter", "RAMSES_GUEST_IP"),
    "backup": ("planb-worker", "docker_worker.api", "PLANB_GUEST_IP"),
}


def unit(name):
    _, module, variable = SERVICES[name]
    return f"""[Unit]
Description=PLAN B {module}
Wants=network-online.target
After=network-online.target docker.service

[Service]
User={lab.USER}
WorkingDirectory={APP}
Environment={variable}={lab.GUESTS[name]['address']}
ExecStart=/usr/bin/python3 -m {module}
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
"""


def guest(name, script, timeout, **options):
    try:
        result = lab.ssh(name, script, capture_output=True, timeout=timeout, **options)
    except subprocess.TimeoutExpired as exc:
        raise lab.LabError(f"Deployment on {name} timed out after {timeout} seconds.") from exc
    if result.returncode:
        raise lab.LabError(f"Deployment failed on {name}: {result.stderr.decode(errors='replace').strip()[-1500:]}")
    return result.stdout.decode(errors="replace").strip()


def archive(ref):
    result = subprocess.run(["git", "archive", "--format=tar", ref, *PATHS], cwd=lab.ROOT, capture_output=True)
    if result.returncode:
        raise lab.LabError(f"Could not read {ref}: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def slow_override():
    """Container health checks start Python, which takes over 2 seconds without hardware acceleration."""
    check = {"healthcheck": {"interval": "60s", "timeout": "30s"}}
    return yaml.safe_dump({"services": {service: check for service in PRIMARIES}})


def start_primaries(*services):
    """Start primaries and wait until each answers from the host with its own identity."""
    files = "-f compose.yaml"
    if lab.accelerator() == "tcg":
        code = base64.b64encode(slow_override().encode()).decode()
        guest("ramses", f"echo {code} | base64 -d > {APP}/compose.slow.yaml", 30)
        files += " -f compose.slow.yaml"
    guest("ramses", f"cd {APP} && RAMSES_GUEST_IP={lab.GUESTS['ramses']['address']} "
                    f"docker compose {files} -p ramses --profile vm up -d {' '.join(services)}", 120)
    waiting = list(services or PRIMARIES)
    deadline = time.monotonic() + 60
    while waiting := [service for service in waiting if not serves(service, "primary")]:
        if time.monotonic() > deadline:
            raise lab.LabError(f"Primaries did not become healthy: {', '.join(waiting)}")
        time.sleep(0.5)


def deploy(name, source, build=True):
    service, _, _ = SERVICES[name]
    guest(name, f"set -e; sudo rm -rf {APP}; sudo install -d -o {lab.USER} {APP}; tar -x -C {APP}",
          120, input=source)
    if build:
        guest(name, f"docker build -q -t {IMAGE} {APP}/demo", 900)
    code = base64.b64encode(unit(name).encode()).decode()
    guest(name, f"set -e; echo {code} | base64 -d | sudo tee /etc/systemd/system/{service}.service > /dev/null; "
                f"sudo systemctl daemon-reload; sudo systemctl enable {service}; sudo systemctl restart {service}", 60)
    if name == "ramses":
        start_primaries()


def main():
    parser = argparse.ArgumentParser(prog="python -m qemu_lab.deploy", description=__doc__)
    parser.add_argument("guests", nargs="+", choices=list(lab.GUESTS), metavar="guest")
    parser.add_argument("--ref", default="origin/docker", help="Git ref with the Docker track (default: %(default)s)")
    parser.add_argument("--skip-build", action="store_true", help="reuse the image already cached in the guest")
    args = parser.parse_args()
    try:
        source = archive(args.ref)
        for name in args.guests:
            deploy(name, source, not args.skip_build)
            print(f"{name}: deployed {args.ref}", flush=True)
    except lab.LabError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
