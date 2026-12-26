"""Measure client recovery under the two batch windows in a dedicated PLAN B lab."""

import argparse
import json
import os
import platform
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Event

import yaml

SERVICES = ("voice", "internet", "sms", "ussd")
CASES = (("voice", 5), ("internet", 2), ("voice", 2), ("internet", 5))
CONTROL = "http://127.0.0.1:8000"
MONITOR = "http://127.0.0.1:8001"
GATEWAY = "http://127.0.0.1:8080"
FAULT = "http://127.0.0.1:8103"
WORKER = "http://127.0.0.1:8101"
EMPTY = {"cpu": 0, "ram_mib": 0}
PERIOD = 0.25


class TrialError(RuntimeError):
    pass


def require(condition, details):
    if not condition:
        raise TrialError(details)


def wait_for(probe, timeout, details):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if answer := probe():
            return answer
        time.sleep(PERIOD)
    raise TrialError(details)


class ClientSamples:
    """Poll each service independently so a slow response cannot delay other services."""

    def __init__(self, request, clock):
        self.request = request
        self.clock = clock
        self.samples = {name: [] for name in SERVICES}
        self.done = Event()
        self.pool = ThreadPoolExecutor(max_workers=len(SERVICES))

    def __enter__(self):
        self.jobs = [self.pool.submit(self.watch, name) for name in SERVICES]
        return self

    def watch(self, name):
        url = f"{GATEWAY}/app/{name}"
        while not self.done.is_set():
            started = self.clock()
            status, body = self.request(url, timeout=6)
            role = body.get("role") if status == 200 and isinstance(body, dict) and body.get("service_id") == name else None
            self.samples[name].append({"start_s": started, "end_s": self.clock(), "http": status, "role": role})
            self.done.wait(max(0, PERIOD - (self.clock() - started)))

    def __exit__(self, *_):
        self.done.set()
        self.pool.shutdown()
        for job in self.jobs:
            job.result()

    def has(self, name, role):
        samples = self.samples[name]
        return bool(samples and samples[-1]["role"] == role)


def metrics(samples, fault_sent, fault_ack):
    first = next((sample for sample in samples if sample["role"] == "backup"
                  and sample["start_s"] >= fault_sent), None)
    require(first is not None, "The client never observed the backup.")
    before = [sample for sample in samples if sample["end_s"] <= first["start_s"]]
    last_failed = next((sample for sample in reversed(before) if sample["role"] is None), None)
    require(last_failed is not None, "Client polling did not observe any unavailable response.")
    return {
        "first_backup_s": round(first["end_s"], 3),
        "from_fault_request_s": round(first["end_s"] - fault_sent, 3),
        "from_fault_ack_s": round(first["end_s"] - fault_ack, 3),
        "last_failed_request_start_s": round(last_failed["start_s"], 3),
        "backup_observation_gap_s": round(first["end_s"] - last_failed["start_s"], 3),
    }


def summarize(records):
    lines = ["| Service | Batch | Passed / attempted | First backup response after fault request, median (range) | "
             "Observed interruption, median | Largest backup observation gap |",
             "| --- | ---: | ---: | ---: | ---: | ---: |"]
    fault_starts = {(row["rep"], row["service"], row["batch_seconds"]): row["observed_s"]
                    for row in records if row.get("event") == "fault_request"}
    for name in SERVICES[:2]:
        for window in (5, 2):
            trials = [row for row in records if row.get("event") == "trial_result"
                      and (row["service"], row["batch_seconds"]) == (name, window)]
            successes = [row["measurement"] for row in trials if row["passed"]]
            durations = [row["from_fault_request_s"] for row in successes]
            interruptions = []
            for row in trials:
                start = fault_starts.get((row.get("rep"), name, window))
                if row["passed"] and start is not None:
                    backup = row["measurement"]["first_backup_s"]
                    first_unavailable = next((sample["end_s"] for sample in row["client_samples"]
                                              if sample["role"] is None and start <= sample["start_s"] < backup), None)
                    if first_unavailable is not None:
                        interruptions.append(backup - first_unavailable)
            formatted = (f"{statistics.median(durations):.2f} s ({min(durations):.2f} to {max(durations):.2f} s)"
                         if durations else "n/a")
            interruption = f"{statistics.median(interruptions):.2f} s" if interruptions else "n/a"
            gap = f"{max(row['backup_observation_gap_s'] for row in successes):.2f} s" if successes else "n/a"
            lines.append(f"| {name.title()} | {window} s | {len(successes)} / {len(trials)} | "
                         f"{formatted} | {interruption} | {gap} |")
    return "\n".join(lines)


class Trial:
    def __init__(self, emit, request, clock, name):
        self.emit = emit
        self.request = request
        self.clock = clock
        self.name = name
        self.incident_id = None
        self.phases = {}

    def read(self, base, path):
        status, body = self.request(f"{base}/{path}", timeout=4)
        require(status == 200 and isinstance(body, dict), f"GET {base}/{path} returned {status}: {body}.")
        return body

    def mark(self, phase, **fields):
        if phase not in self.phases:
            self.phases[phase] = self.clock()
            self.emit(phase, observed_s=round(self.phases[phase], 3), **fields)

    def monitor(self):
        return self.read(MONITOR, f"services/{self.name}")

    def sample_recovery(self, samples):
        monitor = self.monitor()
        if monitor["incident_id"] and monitor["accepted"]:
            if self.incident_id is None:
                self.incident_id = monitor["incident_id"]
            require(monitor["incident_id"] == self.incident_id, "The Monitor replaced the incident.")
            self.mark("incident_detected", incident_id=self.incident_id)
        control = self.read(CONTROL, f"services/{self.name}")
        require(control["status"] != "failed", f"Controller recovery failed: {control}.")
        if control["status"] in ("queued", "starting", "ready"):
            self.mark({"queued": "queued", "starting": "container_starting", "ready": "container_ready"}[control["status"]],
                      incident_id=control["incident_id"])
        route = self.read(GATEWAY, f"routes/{self.name}")
        if route["role"] == "backup" and route["verified"]:
            require(route["incident_id"] == self.incident_id, f"Gateway used another incident: {route}.")
            self.mark("route_backup_verified", route=route)
            return control["status"] == "ready" and samples.has(self.name, "backup")
        return False

    def run(self, deploy, samples, probe_offset):
        wait_for(lambda: all(samples.has(name, "primary") for name in SERVICES), 25, "Client URLs were not all primary.")
        budget = self.read(CONTROL, "budget")
        require(budget["reserved"] == EMPTY and not budget["queue"], f"Expected idle Controller, got {budget}.")
        time.sleep(probe_offset)
        sent = self.clock()
        self.mark("fault_request")
        status, _ = self.request(f"{FAULT}/lab/stop/{self.name}", method="POST", timeout=30)
        ack = self.clock()
        self.mark("fault_response", http=status)
        require(status == 204, f"The fault adapter returned {status}.")
        wait_for(lambda: self.sample_recovery(samples), 100, "There was no verified backup response.")
        measurement = metrics(samples.samples[self.name], sent, ack)
        self.emit("first_client_backup", **measurement)
        for phase in ("incident_detected", "queued", "container_ready", "route_backup_verified"):
            require(phase in self.phases, f"Polling missed required phase {phase}.")
        deploy.start_primaries(self.name)
        wait_for(lambda: self.monitor()["return_eligible"], 65, "Primary did not become eligible for return.")
        status, body = self.request(f"{GATEWAY}/rearm/{self.name}", method="POST", timeout=60)
        self.emit("return_response", http=status, response=body)
        require(status == 200, f"Gateway return failed: {status}, {body}.")
        wait_for(lambda: samples.has(self.name, "primary") and self.monitor()["incident_id"] is None,
                 25, "Primary response or incident cleanup was not observed.")
        route = self.read(GATEWAY, f"routes/{self.name}")
        budget = self.read(CONTROL, "budget")
        require((route["role"], route["incident_id"], route["verified"]) == ("primary", None, True)
                and budget["reserved"] == EMPTY and not budget["queue"], f"Incomplete return: {route}, {budget}.")
        return measurement


def cleanup(trial, deploy, containers):
    """The Control processes are stopped here. Release only the timed incident."""
    errors = []
    try:
        deploy.start_primaries(trial.name)
    except Exception as exc:
        errors.append(str(exc))
    if trial.incident_id:
        for _ in range(3):
            status, _ = trial.request(f"{WORKER}/release", {"service_id": trial.name, "incident_id": trial.incident_id},
                                      "POST", timeout=35)
            if status == 204:
                break
        else:
            errors.append(f"Worker release returned {status}.")
    if remaining := containers():
        errors.append(f"Backup containers remain: {remaining}.")
    return errors


def campaign(args):
    os.environ["PLANB_LAB_DIR"] = str(args.lab_dir.resolve())
    sys.path.insert(0, str(args.qemu_root.resolve()))
    from qemu_lab import deploy, lab
    from qemu_lab.control import Control, export
    from qemu_lab.internet_auto_drill import preflight
    from qemu_lab.internet_drill import backup_containers
    from qemu_lab.services import request

    with lab.exclusive(), args.output.open("x", encoding="utf-8") as trace:
        def write(row):
            trace.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **row}) + "\n")
            trace.flush()

        refs = {key: lab.run("git", "rev-parse", "--verify", f"{ref}^{{commit}}", cwd=lab.ROOT).strip()
                for key, ref in {"qemu": "HEAD", "controller": args.controller_ref,
                                 "monitor_gateway": args.monitor_ref, "docker_deployed": args.docker_ref}.items()}
        write({"event": "campaign", "versions": refs, "accelerator": lab.accelerator(), "python": platform.python_version(),
               "client_poll_target_s": PERIOD, "vms": {name: lab.GUESTS[name] for name in lab.GUESTS}})
        for name in lab.GUESTS:
            deploy.guest(name, "true", 15)
        completed = 0
        for rep in range(1, 4):
            order = CASES if rep % 2 else tuple(reversed(CASES))
            for service, window in order:
                preflight()
                folder, _ = export(refs["controller"], refs["monitor_gateway"])
                path = folder / "services.yaml"
                config = yaml.safe_load(path.read_text(encoding="utf-8"))
                require(config["batch_seconds"] == 5, "Expected the tracked 5-second default.")
                config["batch_seconds"] = window
                path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

                def emit(event, **fields):
                    write({"event": event, "rep": rep, "service": service, "batch_seconds": window, **fields})

                start = time.monotonic()

                def clock():
                    return time.monotonic() - start

                trial = Trial(emit, request, clock, service)
                measurement, error = None, None
                samples = ClientSamples(request, clock)
                print(f"Trial {rep} {service} {window}s", flush=True)
                try:
                    with Control(folder), samples:
                        try:
                            measurement = trial.run(deploy, samples, (rep - 1) * 0.67)
                        except (Exception, KeyboardInterrupt):
                            if trial.incident_id is None and "fault_request" in trial.phases:
                                status, body = request(f"{CONTROL}/services/{service}", timeout=3)
                                if status == 200 and isinstance(body, dict):
                                    trial.incident_id = body.get("incident_id")
                            raise
                    require(not backup_containers(), "A backup container remained after return.")
                    require(all(sample["role"] == "primary" for name in SERVICES if name != service
                                for sample in samples.samples[name]), "An unrelated client probe missed its primary.")
                except (Exception, KeyboardInterrupt) as exc:
                    error = f"{type(exc).__name__}: {exc}"
                passed = error is None
                emit("trial_result", passed=passed, error=error, measurement=measurement,
                     client_samples=[{k: round(v, 3) if isinstance(v, float) else v for k, v in row.items()}
                                     for row in samples.samples[service]],
                     other_checks={name: {"total": len(samples.samples[name]),
                                          "non_primary": sum(row["role"] != "primary" for row in samples.samples[name])}
                                   for name in SERVICES if name != service})
                completed += int(passed)
                print(f"{'PASS' if passed else 'FAIL'} {service} {window}s: {measurement or error}", flush=True)
                if not passed and "fault_request" in trial.phases:
                    errors = cleanup(trial, deploy, backup_containers)
                    emit("cleanup", errors=errors)
                    require(not errors, f"Cannot safely continue after failed cleanup: {errors}.")
                if error and error.startswith("KeyboardInterrupt:"):
                    return 1
        write({"event": "campaign_complete", "passed": completed, "attempted": 12})
    return int(completed == 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu-root", type=Path, help="qemu checkout containing PR #42")
    parser.add_argument("--lab-dir", type=Path, help="dedicated lab with both guests running")
    parser.add_argument("--output", type=Path, help="new JSONL evidence file")
    parser.add_argument("--controller-ref", default="origin/orchestrator")
    parser.add_argument("--monitor-ref", default="origin/main")
    parser.add_argument("--docker-ref", default="origin/docker", help="Docker ref already deployed to the two guests")
    parser.add_argument("--summarize", type=Path, help="print a Markdown table from recorded JSONL without starting the lab")
    args = parser.parse_args()
    if args.summarize:
        print(summarize([json.loads(line) for line in args.summarize.read_text(encoding="utf-8").splitlines()]))
        return 0
    if not (args.qemu_root and args.lab_dir and args.output):
        parser.error("live mode requires --qemu-root, --lab-dir and --output")
    return campaign(args)


if __name__ == "__main__":
    sys.exit(main())
