"""Fail Internet over to the backup guest and return it, using the Monitor, Controller and Gateway.

The operator actions are stopping the primary, restoring it and approving the return.
"""
import argparse
import sys
import threading
import time
import uuid
from pathlib import Path

from qemu_lab import deploy, lab
from qemu_lab.control import CONTROLLER_URL, GATEWAY_URL, MONITOR_URL, Control, export
from qemu_lab.internet_drill import (
    FAULT_URL, OTHERS, SERVICE, DrillError, Trace, Watch,
    backup_containers, cleanup_failed_drill, default_trace, require, wait_until,
)
from qemu_lab.services import BACKUP, PRIMARY, request, serves

EMPTY = {"cpu": 0, "ram_mib": 0}
INTERNET = {"cpu": 1, "ram_mib": 1024}


def read(url):
    status, body = request(url, timeout=3)
    require(status == 200 and body is not None, f"{url} returned {status}.")
    return body


def monitored(service=SERVICE):
    return read(f"{MONITOR_URL}/services/{service}")


def controlled(service=SERVICE):
    return read(f"{CONTROLLER_URL}/services/{service}")


class Client:
    """Keep requesting one URL, as a user would, and record each change in what it returns."""

    def __init__(self, url=f"{GATEWAY_URL}/app/{SERVICE}", interval=0.25):
        self.url, self.interval = url, interval
        self.requests, self.changes = 0, []
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def ask(self):
        status, body = request(self.url, timeout=10)
        if status == 200 and body and body.get("service_id") == SERVICE:
            return body.get("role")
        return "unavailable"

    def run(self):
        start = time.monotonic()
        while not self.done.is_set():
            answer = self.ask()
            self.requests += 1
            if not self.changes or self.changes[-1]["answer"] != answer:
                self.changes.append({"answer": answer, "at_s": round(time.monotonic() - start, 3)})
            self.done.wait(self.interval)

    def answers(self):
        return [change["answer"] for change in self.changes]

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.done.set()
        self.thread.join()


def active_incident():
    """The Internet incident the Monitor has opened, if any."""
    status, body = request(f"{MONITOR_URL}/services/{SERVICE}", timeout=3)
    incident_id = body.get("incident_id") if status == 200 and body else None
    return {"incident_id": incident_id, "service_id": SERVICE} if incident_id else None


class IncidentRecord:
    """Remember the drill's incident as soon as any Control program shows it.

    Cleanup needs the ID after Control stops, even if the Monitor is already gone.
    """

    def __init__(self):
        self.incident = None

    def observe(self):
        # Keep the first ID, because the backup belongs to it.
        for url in (MONITOR_URL, CONTROLLER_URL):
            if self.incident is None:
                status, body = request(f"{url}/services/{SERVICE}", timeout=3)
                if status == 200 and body and body.get("incident_id"):
                    self.incident = {"incident_id": body["incident_id"], "service_id": SERVICE}
        return self.incident


def cleanup(incident):
    """Restore the primary and release the drill's backup. Control must be stopped."""
    if incident:
        return cleanup_failed_drill(incident, True)
    # The worker waits for a running recovery, then accepts an unused ID only if no backup exists.
    # It refuses with 409 if there is one, so a backup of unknown ownership is reported, not removed.
    unused = {"incident_id": str(uuid.uuid4()), "service_id": SERVICE}
    return [f"the incident ID is unknown; {error}" for error in cleanup_failed_drill(unused, True)]


def only_internet_moved():
    for service in OTHERS:
        require(monitored(service)["incident_id"] is None, f"The Monitor opened an incident for {service}.")
        state = controlled(service)
        require(state["status"] == "primary" and state["incident_id"] is None, f"The Controller moved {service}.")
        require(request(f"{GATEWAY_URL}/app/{service}", timeout=10) ==
                (200, {"service_id": service, "role": "primary"}), f"The Gateway moved {service}.")


def preflight():
    for service in PRIMARY:
        require(serves(service, "primary"), f"{service} primary is not healthy. Deploy to ramses first.")
    for name in lab.GUESTS:
        require(lab.heartbeat(name), f"The heartbeat on {name} does not answer.")
    require(not backup_containers(), "A backup container already exists. Release it first.")


def route():
    return read(f"{GATEWAY_URL}/routes/{SERVICE}")


def fail_over(trace, client, record):
    """Follow the outage until the client is served by the backup."""
    wait_until(lambda: record.observe() and monitored()["accepted"], "The Monitor did not report the outage.", 45)
    incident = record.incident
    require(active_incident() == incident, "The Monitor changed the incident.")
    trace.add("incident_accepted", **incident)
    wait_until(lambda: controlled()["status"] in ("ready", "failed"), "The Controller did not finish recovery.", 75)
    state = controlled()
    trace.add("controller_result", **state)
    require(state["status"] == "ready", f"Recovery failed: {state['error']}")
    require(state["incident_id"] == incident["incident_id"], "The Controller used another incident.")
    require(state["backup_url"] == f"http://127.0.0.1:{BACKUP[SERVICE]}", "Unexpected backup URL.")

    wait_until(lambda: client.answers()[-1] == "backup", "The client was not switched to the backup.", 30)
    current = route()
    require((current["role"], current["incident_id"], current["verified"]) ==
            ("backup", incident["incident_id"], True), f"Unexpected route: {current}")
    containers = backup_containers()
    require([line.split()[0] for line in containers] == [f"planb-{SERVICE}-backup"],
            f"Unexpected backup containers: {containers}")
    budget = read(f"{CONTROLLER_URL}/budget")
    require(budget["reserved"] == INTERNET and not budget["queue"], f"Unexpected budget: {budget}")
    only_internet_moved()
    trace.add("client_on_backup", containers=containers, reserved=budget["reserved"])


def fail_back(trace, client, incident):
    """Restore the primary, approve the return and confirm that nothing stays reserved."""
    deploy.start_primaries(SERVICE)
    trace.add("primary_restored")
    wait_until(lambda: monitored()["return_eligible"], "The Monitor did not mark the primary ready to return.", 60)
    require(active_incident() == incident, "The Monitor opened a second incident.")
    require(client.answers()[-1] == "backup", "The client left the backup before the return was approved.")
    trace.add("return_eligible")

    for attempt in range(1, 4):
        started = time.monotonic()
        status, body = request(f"{GATEWAY_URL}/rearm/{SERVICE}", method="POST", timeout=60)
        trace.add("return_approved" if status == 200 else "return_refused", attempt=attempt, http=status,
                  seconds=round(time.monotonic() - started, 3), result=body)
        if status != 409:
            break
        # 409 means "retry when ready". A Gateway sync already in progress can undo the approved route.
        time.sleep(1)
        require(active_incident() == incident, "The incident changed after the return was refused.")
    require(status == 200, f"The approved return failed with {status}: {body}")
    wait_until(lambda: client.answers()[-1] == "primary", "The client was not returned to the primary.", 30)
    wait_until(lambda: monitored()["incident_id"] is None, "The Monitor did not close the incident.", 30)
    require(not backup_containers(), "The backup container still exists after the return.")
    state, budget, current = controlled(), read(f"{CONTROLLER_URL}/budget"), route()
    require((state["status"], state["incident_id"]) == ("primary", None), f"Unexpected Controller state: {state}")
    require(budget["reserved"] == EMPTY and not budget["queue"], f"Capacity is still reserved: {budget}")
    require((current["role"], current["incident_id"]) == ("primary", None), f"Unexpected route: {current}")
    only_internet_moved()
    trace.add("capacity_released", reserved=budget["reserved"])


def drill(trace, control):
    """control is a context manager that runs the Controller, Monitor and Gateway."""
    preflight()
    record, stopped = IncidentRecord(), False
    try:
        with Watch() as others, control:
            budget = read(f"{CONTROLLER_URL}/budget")
            require(budget["reserved"] == EMPTY and not budget["queue"], f"The Controller is not idle: {budget}")
            with Client() as client:
                wait_until(lambda: client.answers() == ["primary"], "The client URL does not serve the primary.", 10)
                trace.add("control_ready", client_url=client.url, budget=budget["total"])
                stopped = True
                try:
                    status, _ = request(f"{FAULT_URL}/lab/stop/{SERVICE}", method="POST", timeout=30)
                    require(status == 204, f"The fault adapter returned {status}.")
                    trace.add("primary_stopped")
                    fail_over(trace, client, record)
                    fail_back(trace, client, record.incident)
                except BaseException:
                    record.observe()  # Last chance before Control stops.
                    raise
            trace.add("client", requests=client.requests, changes=client.changes)
            require(client.answers() == ["primary", "unavailable", "backup", "primary"],
                    f"The client saw an unexpected sequence: {client.answers()}")
        trace.add("other_services", checks=others.checks, misses=len(others.misses))
        require(others.checks and not others.misses, f"Other services missed checks: {others.misses}")
        down = [service for service in OTHERS if not serves(service, "primary")]
        require(not down, f"Other services are down after the drill: {down}")
    except BaseException as exc:
        trace.add("failed", error=str(exc) or type(exc).__name__)
        errors = cleanup(record.incident) if stopped else []
        if errors:
            trace.add("cleanup_incomplete", errors=errors)
            raise DrillError(f"{exc}; cleanup incomplete: {'; '.join(errors)}") from exc
        trace.add("cleanup_complete", backup_release_checked=stopped)
        raise
    trace.add("passed")


def main():
    parser = argparse.ArgumentParser(prog="python -m qemu_lab.internet_auto_drill", description=__doc__)
    parser.add_argument("--trace", type=Path, default=default_trace("internet-auto"))
    parser.add_argument("--controller-ref", default="origin/orchestrator", help="default: %(default)s")
    parser.add_argument("--monitor-ref", default="origin/main", help="Monitor and Gateway; default: %(default)s")
    args = parser.parse_args()
    try:
        # Hold the lock until cleanup has finished, not only while Control runs.
        with lab.exclusive():
            folder, commits = export(args.controller_ref, args.monitor_ref)
            trace = Trace(args.trace)
            trace.add("versions", **commits)
            drill(trace, Control(folder))
    except (DrillError, lab.LabError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Trace: {args.trace}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
