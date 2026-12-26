"""Stop the Internet primary, recover it with the backup worker, restore it and release the backup.

This calls the worker directly. It does not cover the Monitor, Controller or Gateway.
"""
import argparse
import json
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from qemu_lab import deploy, lab
from qemu_lab.services import BACKUP, PRIMARY, request, serves

SERVICE = "internet"
OTHERS = [name for name in PRIMARY if name != SERVICE]
FAULT_URL = "http://127.0.0.1:8103"
WORKER_URL = "http://127.0.0.1:8101"


class DrillError(RuntimeError):
    pass


class Trace:
    def __init__(self, path):
        self.path = path
        self.start = time.monotonic()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")

    def add(self, event, **details):
        entry = {"at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                 "elapsed_s": round(time.monotonic() - self.start, 3), "event": event, **details}
        with open(self.path, "a", encoding="utf-8", newline="\n") as target:
            target.write(json.dumps(entry) + "\n")
        print(f"{entry['elapsed_s']:8.2f}s  {event}  {json.dumps(details) if details else ''}", flush=True)


class Watch:
    """Keep checking that the other primaries stay up."""

    def __init__(self):
        self.checks, self.misses = 0, []
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        while not self.done.is_set():
            for service in OTHERS:
                self.checks += 1
                if not serves(service, "primary"):
                    self.misses.append(service)
            self.done.wait(1)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.done.set()
        self.thread.join()


def require(condition, message):
    if not condition:
        raise DrillError(message)


def wait_until(check, message, timeout):
    deadline = time.monotonic() + timeout
    while not check():
        require(time.monotonic() < deadline, message)
        time.sleep(0.25)


def backup_containers():
    return sorted(deploy.guest(
        "backup", "docker ps --all --filter label=planb.worker=docker --format '{{.Names}} {{.ID}}'", 30).splitlines())


def cleanup_failed_drill(incident, recovery_requested):
    """Restore the primary and independently confirm release of the drill backup."""
    errors = []
    try:
        deploy.start_primaries(SERVICE)
    except Exception as exc:
        errors.append(f"primary restoration failed: {exc}")

    if recovery_requested:
        release_error = None
        for attempt in range(3):
            if attempt:
                time.sleep(1)
            try:
                status, _ = request(f"{WORKER_URL}/release", incident, "POST", timeout=30)
                require(status == 204, f"release returned {status if status is not None else 'no response'}")
                require(not any(
                    entry.split()[0] == f"planb-{SERVICE}-backup" for entry in backup_containers()
                ), "the Internet backup still exists")
            except Exception as exc:
                release_error = str(exc)
            else:
                release_error = None
                break
        if release_error is not None:
            errors.append(f"backup release not confirmed after three attempts: {release_error}")
    return errors


def drill(trace, healthy_checks=5, interval=2):
    incident = {"incident_id": str(uuid.uuid4()), "service_id": SERVICE}
    for service in PRIMARY:
        require(serves(service, "primary"), f"{service} primary is not healthy. Deploy to ramses first.")
    for name in lab.GUESTS:
        require(lab.heartbeat(name), f"The heartbeat on {name} does not answer.")
    require(not backup_containers(), "A backup container already exists. Release it first.")
    trace.add("ready", **incident)
    recovery_requested = False
    try:
        with Watch() as others:
            status, _ = request(f"{FAULT_URL}/lab/stop/{SERVICE}", method="POST", timeout=30)
            require(status == 204, f"The fault adapter returned {status}.")
            trace.add("primary_stopped")
            require(not serves(SERVICE, "primary"), "The Internet primary still answers.")

            started = time.monotonic()
            recovery_requested = True
            status, result = request(f"{WORKER_URL}/recover", incident, "POST", timeout=60)
            took = round(time.monotonic() - started, 3)
            expected = {"incident_id": incident["incident_id"], "status": "ready",
                        "backup_url": f"http://127.0.0.1:{BACKUP[SERVICE]}"}
            trace.add("worker_result", http=status, seconds=took, result=result)
            require((status, result) == (200, expected), "The worker did not report the expected backup.")
            require(serves(SERVICE, "backup"), "The backup URL did not return the Internet backup identity.")
            containers = backup_containers()
            require([line.split()[0] for line in containers] == [f"planb-{SERVICE}-backup"],
                    f"Unexpected backup containers: {containers}")
            trace.add("backup_serving", containers=containers)

            require(request(f"{WORKER_URL}/recover", incident, "POST", timeout=60) == (200, expected),
                    "Repeating the incident did not return the same result.")
            require(backup_containers() == containers, "Repeating the incident changed the backup container.")
            trace.add("retry_reused_backup")

            deploy.start_primaries(SERVICE)
            for count in range(healthy_checks):
                if count:
                    time.sleep(interval)
                require(serves(SERVICE, "primary"), "The restored primary failed a health check.")
            require(serves(SERVICE, "backup"), "The backup stopped before it was released.")
            trace.add("primary_restored", healthy_checks=healthy_checks)

            for attempt in (1, 2):
                status, _ = request(f"{WORKER_URL}/release", incident, "POST", timeout=30)
                require(status == 204, f"Release attempt {attempt} returned {status}.")
            require(not backup_containers(), "The backup container still exists after release.")
            require(not serves(SERVICE, "backup"), "The backup URL still answers after release.")
            require(serves(SERVICE, "primary"), "The primary stopped answering after release.")
            trace.add("backup_released")
        trace.add("other_services", checks=others.checks, misses=len(others.misses))
        require(others.checks and not others.misses, f"Other services missed checks: {others.misses}")
        # An outage after the last sample would otherwise go unnoticed.
        down = [service for service in OTHERS if not serves(service, "primary")]
        require(not down, f"Other services are down after the drill: {down}")
    except BaseException as exc:
        cleanup_errors = cleanup_failed_drill(incident, recovery_requested)
        trace.add("failed", error=str(exc) or type(exc).__name__)
        if cleanup_errors:
            trace.add("cleanup_incomplete", errors=cleanup_errors)
            raise DrillError(f"{exc}; cleanup incomplete: {'; '.join(cleanup_errors)}") from exc
        trace.add("cleanup_complete", backup_release_checked=recovery_requested)
        raise
    trace.add("passed")


def default_trace(name):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return lab.lab_dir() / "drills" / f"{name}-{stamp}-{uuid.uuid4().hex[:8]}.jsonl"


def main():
    parser = argparse.ArgumentParser(prog="python -m qemu_lab.internet_drill", description=__doc__)
    parser.add_argument("--trace", type=Path, default=default_trace("internet"))
    args = parser.parse_args()
    try:
        with lab.exclusive():
            drill(Trace(args.trace))
    except (DrillError, lab.LabError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Trace: {args.trace}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
