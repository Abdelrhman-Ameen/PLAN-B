"""Exercise the full Ramses VM outage on a dedicated two-guest PLAN B lab."""

import argparse
import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path

from orchestrator.scheduler import Capacity, Incident, Scheduler, load_inventory

INVENTORY = Path(__file__).resolve().parents[1] / "services.yaml"
SERVICES = ("voice", "internet", "sms", "ussd")
CONTROLLER = "http://127.0.0.1:8000"
MONITOR = "http://127.0.0.1:8001"
GATEWAY = "http://127.0.0.1:8080"
WORKER = "http://127.0.0.1:8101"
EMPTY = {"cpu": 0, "ram_mib": 0}
STAGES = (
    ({"cpu": 1, "ram_mib": 1024}, ("voice",), {"cpu": 1, "ram_mib": 512}),
    ({"cpu": 2, "ram_mib": 2048}, ("voice", "internet"), {"cpu": 2, "ram_mib": 1536}),
    ({"cpu": 4, "ram_mib": 2048}, SERVICES, {"cpu": 4, "ram_mib": 2048}),
)


class DrillError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise DrillError(message)


def priority_fixture():
    """Run the real scheduler with an alternate priority table and a fake clock."""
    inventory = load_inventory(INVENTORY)
    results = []
    for priorities, expected in (
        ({}, [("voice",), ("internet",), ("sms", "ussd")]),
        ({"internet": 1, "voice": 2}, [("internet",), ("voice",), ("sms", "ussd")]),
    ):
        now = 0
        profiles = {
            name: replace(spec, priority=priorities.get(name, spec.priority))
            for name, spec in inventory.services.items()
        }
        scheduler = Scheduler(replace(inventory, services=profiles), clock=lambda: now)
        incidents = {name: Incident(f"fixture-{name}", name) for name in SERVICES}
        for name in reversed(SERVICES):
            scheduler.enqueue(incidents[name])
        scheduler.enqueue(incidents["voice"])
        require(not scheduler.admit(), "The fixture admitted work before the batch closed.")
        now = inventory.batch_seconds
        observed = []
        reservations = []
        for limits, _, _ in STAGES:
            budget = Capacity(**limits)
            observed.append(tuple(item.service_id for item in scheduler.set_budget(budget)))
            state = scheduler.snapshot()
            require(state.reserved.fits_within(budget), "The fixture oversubscribed its budget.")
            reservations.append(vars(state.reserved))
        require(observed == expected, f"Unexpected fixture order: {observed}.")
        for incident in incidents.values():
            require(scheduler.release(incident), f"Missing fixture reservation for {incident.service_id}.")
        state = scheduler.snapshot()
        require(state.reserved == Capacity(**EMPTY) and not state.queued and not state.collecting,
                "The fixture did not finish empty.")
        results.append({"priorities": {key: spec.priority for key, spec in profiles.items()},
                        "admitted_by_stage": observed, "reserved_by_stage": reservations,
                        "final_reserved": vars(state.reserved)})
    return {"kind": "scheduler_fixture", "status": "passed", "scenarios": results}


class SiteDrill:
    def __init__(self, trace, request, wait_until, containers):
        self.trace = trace
        self.request = request
        self.wait_until = wait_until
        self.containers = containers
        self.incidents = {}

    def read(self, url, method="GET", data=None, expected_type=dict):
        status, body = self.request(url, data, method, timeout=5)
        require(status == 200 and isinstance(body, expected_type), f"{method} {url} returned {status}: {body}.")
        return body

    def budget(self, total=None):
        url = f"{CONTROLLER}/budget"
        budget = self.read(url) if total is None else self.read(url, "PUT", total)
        for resource in EMPTY:
            reserved = budget["reserved"][resource]
            require(0 <= reserved <= budget["total"][resource]
                    and reserved + budget["available"][resource] == budget["total"][resource],
                    f"Invalid budget accounting: {budget}.")
        return budget

    def client(self, name, role):
        return self.request(f"{GATEWAY}/app/{name}", timeout=6) == (200, {"service_id": name, "role": role})

    def incident(self, name):
        state = self.read(f"{MONITOR}/services/{name}")
        incident = state["incident_id"]
        if incident:
            known = self.incidents.setdefault(name, incident)
            require(incident == known, f"Monitor replaced the incident for {name}.")
        return state

    def site_alerts(self):
        return [alert for alert in self.read(f"{MONITOR}/alerts", expected_type=list)
                if alert.get("code") == "SITE_UNREACHABLE" and alert.get("site_id") == "ramses"]

    def capture_outage(self):
        def accepted():
            states = [self.incident(name) for name in SERVICES]
            alerts = self.site_alerts()
            require(len(alerts) <= 1, "The Monitor published duplicate Ramses outage alerts.")
            return alerts and all(state["incident_id"] and state["accepted"] for state in states)

        self.wait_until(accepted, "Expected one site alert and four accepted service incidents.", 90)
        require(len(set(self.incidents.values())) == len(SERVICES), "Incident IDs were reused across services.")
        self.outage_alert = self.site_alerts()
        self.trace.add("outage_detected", alerts=self.outage_alert, incidents=self.incidents)

    def verify_stage(self, number, total, ready, reserved):
        waiting = tuple(name for name in SERVICES if name not in ready)

        def settled():
            budget = self.budget()
            require(budget["total"] == total, f"Budget changed during stage {number}: {budget}.")
            require(all(budget["reserved"][key] <= reserved[key] for key in EMPTY),
                    f"Unexpected admission in stage {number}: {budget}.")
            for name in SERVICES:
                state = self.read(f"{CONTROLLER}/services/{name}")
                require(state["incident_id"] == self.incidents[name], f"Controller used a different incident for {name}.")
                require(state["status"] != "failed", f"Recovery failed for {name}: {state}.")
                if name in waiting:
                    require(state["status"] == "queued", f"{name} started in stage {number} before its budget increase.")
                elif state["status"] != "ready":
                    return False
            return all(self.client(name, "backup") for name in ready)

        self.wait_until(settled, f"Stage {number} did not reach its expected client routes.", 120)
        budget = self.budget()
        require(budget["reserved"] == reserved and tuple(item["service_id"] for item in budget["queue"]) == waiting,
                f"Unexpected final budget in stage {number}: {budget}.")
        routes = {name: self.read(f"{GATEWAY}/routes/{name}") for name in ready}
        for name, route in routes.items():
            require((route["role"], route["incident_id"], route["verified"]) == ("backup", self.incidents[name], True),
                    f"The client route for {name} was not verified: {route}.")
        for name in waiting:
            status, _ = self.request(f"{GATEWAY}/app/{name}", timeout=6)
            require(status == 503, f"Expected 503 while {name} waits, got {status}.")
        containers = self.containers()
        require(sorted(line.split()[0] for line in containers) == sorted(f"planb-{name}-backup" for name in ready),
                f"Unexpected backup containers in stage {number}: {containers}.")
        require(self.site_alerts() == self.outage_alert, "The Ramses outage alert changed before the guest returned.")
        for name in SERVICES:
            require(self.incident(name)["incident_id"] == self.incidents[name], f"Monitor lost the incident for {name}.")
        self.trace.add("budget_stage_verified", stage=number, budget=budget, routes=routes, containers=containers)
        return set(containers)

    def return_to_primary(self, name):
        self.wait_until(lambda: self.incident(name)["return_eligible"], f"{name} was not eligible for return.", 90)
        require(self.client(name, "backup"), f"{name} left its backup before approval.")
        for attempt in range(1, 4):
            status, body = self.request(f"{GATEWAY}/rearm/{name}", method="POST", timeout=60)
            self.trace.add("return_attempt", service=name, attempt=attempt, http=status, response=body)
            if status == 200:
                break
            require(status in (None, 409, 503), f"Return of {name} failed with {status}: {body}.")
            time.sleep(1)
            controller = self.read(f"{CONTROLLER}/services/{name}")
            if controller["incident_id"] is None:
                break  # The reset may have completed after the Gateway response was lost.
            require(controller["incident_id"] == self.incidents[name] and self.incident(name)["return_eligible"],
                    f"Return of {name} is no longer eligible for retry.")

        def returned():
            controller = self.read(f"{CONTROLLER}/services/{name}")
            route = self.read(f"{GATEWAY}/routes/{name}")
            return ((controller["status"], controller["incident_id"]) == ("primary", None)
                    and (route["role"], route["incident_id"], route["verified"]) == ("primary", None, True)
                    and self.incident(name)["incident_id"] is None and self.client(name, "primary"))

        self.wait_until(returned, f"No verified and cleared primary route for {name} after approval.", 50)
        require(all(line.split()[0] != f"planb-{name}-backup" for line in self.containers()),
                f"The {name} backup still exists after return.")
        self.trace.add("primary_return_verified", service=name, budget=self.budget())

    def cleanup(self):
        """Only release backups whose incident IDs were recorded in this run."""
        errors = []
        for name, incident in self.incidents.items():
            payload = {"service_id": name, "incident_id": incident}
            for _ in range(3):
                status, _ = self.request(f"{WORKER}/release", payload, "POST", timeout=35)
                if status == 204:
                    break
            else:
                errors.append(f"{name} cleanup returned {status}")
        remaining = self.containers()
        if remaining:
            errors.append(f"remaining backup containers: {remaining}")
        return errors


def verify_creates(raw, incidents):
    """Check Docker's creation events, including containers that later disappeared."""
    events = [json.loads(line)["Actor"]["Attributes"] for line in raw.splitlines() if line]
    observed = sorted((event.get("planb.service", ""), event.get("planb.incident", "")) for event in events)
    require(observed == sorted(incidents.items()), f"Unexpected backup creation events: {observed}.")
    return dict(observed)


def live_drill(args):
    root = args.qemu_root.resolve()
    require((root / "qemu_lab" / "control.py").is_file(), "Use a qemu checkout containing PR #42.")
    os.environ["PLANB_LAB_DIR"] = str(args.lab_dir.resolve())
    sys.path.insert(0, str(root))
    from qemu_lab import deploy, lab
    from qemu_lab.control import Control, export
    from qemu_lab.internet_auto_drill import preflight
    from qemu_lab.internet_drill import DrillError as QemuDrillError
    from qemu_lab.internet_drill import Trace, backup_containers, default_trace, wait_until
    from qemu_lab.network_smoke import accepts
    from qemu_lab.services import request

    with lab.exclusive():
        path = args.trace or default_trace("site-outage")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=False)
        trace = Trace(path)
        print(f"Trace: {path}", flush=True)
        drill = SiteDrill(trace, request, wait_until, backup_containers)
        fault_requested = False

        def restore():
            lab.start("ramses", vcpus=args.ramses_vcpus, ram_mib=args.ramses_ram_mib)
            lab.wait_ready("ramses", timeout=300)
            deploy.start_primaries()

        try:
            busy = [port for port in (8000, 8001, 8080) if accepts("127.0.0.1", port)]
            require(not busy, f"Host Control ports are already in use: {busy}.")
            # Prove these are the guests for the selected lab key before making any changes.
            for name in ("ramses", "backup"):
                require((lab.guest_dir(name) / "disk.qcow2").is_file(), f"No {name} disk in the selected lab.")
                deploy.guest(name, "true", 15)
            preflight()
            controller_ref = lab.run("git", "rev-parse", "--verify", f"{args.controller_ref}^{{commit}}",
                                     cwd=INVENTORY.parent).strip()
            folder, commits = export(controller_ref, args.monitor_ref)
            commits["controller"] = controller_ref
            commits["qemu"] = lab.run("git", "rev-parse", "HEAD", cwd=root).strip()
            trace.add("versions", **commits)
            with Control(folder):
                start_budget = drill.budget(STAGES[0][0])
                require(start_budget["reserved"] == EMPTY and not start_budget["queue"], "The Controller is not idle.")
                require(not drill.site_alerts(), "There is already a Ramses site alert.")
                for name in SERVICES:
                    require(drill.incident(name)["incident_id"] is None and drill.client(name, "primary"),
                            f"The {name} client does not start at a healthy primary.")
                events_since = int(deploy.guest("backup", "date +%s", 15))
                trace.add("fault_requested", guest="ramses", budget=start_budget,
                          client_urls={name: f"{GATEWAY}/app/{name}" for name in SERVICES})
                fault_requested = True
                try:
                    require(lab.stop("ramses", timeout=30, force=True), "Ramses was not running at fault injection.")
                    trace.add("ramses_powered_off")
                    drill.capture_outage()
                    before = set()
                    for number, (total, ready, reserved) in enumerate(STAGES, 1):
                        if number > 1:
                            trace.add("budget_increased", stage=number, budget=drill.budget(total))
                        current = drill.verify_stage(number, total, ready, reserved)
                        require(before <= current, f"An already running backup was replaced in stage {number}.")
                        require(lab.heartbeat("backup"), "Backup heartbeat stopped during the Ramses outage.")
                        before = current
                    restore()
                    trace.add("ramses_restored")
                    for name in SERVICES:
                        drill.return_to_primary(name)
                    final = drill.budget()
                    require(final["reserved"] == EMPTY and not final["queue"] and not backup_containers(),
                            f"Backup resources remain after the drill: {final}.")
                    wait_until(lambda: not drill.site_alerts(), "Ramses site alert did not clear.", 30)
                    events_until = int(deploy.guest("backup", "date +%s", 15)) + 1
                    events = deploy.guest("backup", f"docker events --since {events_since} --until {events_until} "
                                          "--filter type=container --filter event=create "
                                          "--filter label=planb.worker=docker --format '{{json .}}'", 30)
                    trace.add("backup_creates_verified", incidents=verify_creates(events, drill.incidents))
                    trace.add("final_budget", budget=final)
                except BaseException:
                    # Capture still-visible IDs before Control exits. Do not release an unknown instance.
                    for name in SERVICES:
                        if name not in drill.incidents:
                            try:
                                status, body = request(f"{CONTROLLER}/services/{name}", timeout=2)
                                if status == 200 and body and body.get("incident_id"):
                                    drill.incidents[name] = body["incident_id"]
                            except Exception as exc:
                                trace.add("incident_capture_failed", service=name, error=str(exc))
                    raise
        except (Exception, KeyboardInterrupt) as exc:
            trace.add("failed", error=str(exc) or type(exc).__name__)
            if fault_requested:
                errors = []
                for step in (restore, drill.cleanup):
                    try:
                        errors.extend(step() or [])
                    except Exception as cleanup_error:
                        errors.append(str(cleanup_error))
                trace.add("cleanup_incomplete" if errors else "cleanup_verified", errors=errors)
            if isinstance(exc, (lab.LabError, QemuDrillError)):
                raise DrillError(str(exc)) from exc
            raise
        trace.add("passed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", action="store_true", help="exercise the scheduler only, without the lab")
    parser.add_argument("--trace", type=Path, help="write to a new file")
    parser.add_argument("--qemu-root", type=Path, help="qemu checkout with the shared lab tools")
    parser.add_argument("--lab-dir", type=Path, help="dedicated lab with both guests already running")
    parser.add_argument("--power-cut-ramses", action="store_true", help="allow the drill to shut down the lab Ramses VM")
    parser.add_argument("--controller-ref", default="HEAD", help="committed Controller ref from this checkout (default: HEAD)")
    parser.add_argument("--monitor-ref", default="origin/main", help="committed Monitor and Gateway ref")
    parser.add_argument("--ramses-vcpus", type=int, help="restore with this CPU count if non-default")
    parser.add_argument("--ramses-ram-mib", type=int, help="restore with this RAM size if non-default")
    args = parser.parse_args(argv)
    if not args.fixture and not (args.qemu_root and args.lab_dir and args.power_cut_ramses):
        parser.error("live mode requires --qemu-root, --lab-dir and --power-cut-ramses")
    try:
        if args.fixture:
            result = json.dumps(priority_fixture(), indent=2) + "\n"
            if args.trace:
                with args.trace.open("x", encoding="utf-8") as file:
                    file.write(result)
            print(result, end="")
        else:
            live_drill(args)
    except (DrillError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
