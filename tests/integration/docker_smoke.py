"""Run the live Voice drill from the assembled lab with python -m tests.integration.docker_smoke."""
import argparse
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from datetime import datetime, timezone

from qemu_lab import deploy, lab
from qemu_lab.internet_drill import DrillError, Trace, backup_containers, require, wait_until
from qemu_lab.services import request, serves

GATEWAY = "http://127.0.0.1:8080"
CONTROL = "http://127.0.0.1:8000"
FAULT = "http://127.0.0.1:8103/lab/stop/voice"
CLIENT = GATEWAY + "/app/voice"
OTHERS = ("internet", "sms", "ussd")


def get(url):
    status, data = request(url, timeout=3)
    require(status == 200, f"{url} returned {status}")
    return data


def check_others():
    for name in OTHERS:
        expected = {"service_id": name, "role": "primary"}
        require(get(f"{GATEWAY}/app/{name}") == expected, f"{name} left its primary")


def check_idle(monitor):
    require(get(monitor + "/alerts") == [], "Monitor has active alerts")
    budget = get(CONTROL + "/budget")
    require(budget["reserved"] == {"cpu": 0, "ram_mib": 0} and not budget["queue"],
            "Controller has pending or reserved work")
    state = get(CONTROL + "/services/voice")
    require(state["status"] == "primary" and state["incident_id"] is None, "Voice is not idle")
    require(get(CLIENT) == {"service_id": "voice", "role": "primary"}, "Voice is not on Ramses")
    return budget


def watch_others(done):
    checks = 0
    while not done.is_set():
        check_others()
        checks += len(OTHERS)
        done.wait(1)
    return checks


def rearm(trace, monitor, incident_id):
    for attempt in range(1, 4):
        status, result = request(GATEWAY + "/rearm/voice", method="POST", timeout=75)
        trace.add("rearm", attempt=attempt, http=status, route=result)
        if status == 200:
            require(result["verified"] and result["role"] == "primary", "Return was not verified")
            return
        require(status in (None, 503, 409), f"Rearm returned {status}: {result}")

        retry = False

        def reset_progress():
            nonlocal retry
            control = get(CONTROL + "/services/voice")
            health = get(monitor + "/services/voice")
            route = get(GATEWAY + "/routes/voice")
            active_ids = (control["incident_id"], health["incident_id"], route["incident_id"])
            require(all(active in (None, incident_id) for active in active_ids),
                    "Voice incident changed during return")
            retry = (attempt < 3
                     and control["incident_id"] == health["incident_id"] == incident_id
                     and health["return_eligible"]
                     and route["incident_id"] == incident_id
                     and route["verified"] and route["role"] == "primary")
            if retry:
                return True
            if any(active_ids) or control["status"] != "primary":
                return False
            if not route["verified"] or route["role"] != "primary":
                return False
            if request(CLIENT, timeout=3) != (200, {"service_id": "voice", "role": "primary"}):
                return False
            budget = get(CONTROL + "/budget")
            return (budget["reserved"] == {"cpu": 0, "ram_mib": 0} and not budget["queue"]
                    and not backup_containers() and not serves("voice", "backup"))

        # A non-success response can leave an in-flight reset. Give it time before a retry.
        time.sleep(3)
        wait_until(reset_progress, f"Could not confirm Voice reset after rearm returned {status}", 30)
        if not retry:
            trace.add("reset_confirmed", incident_id=incident_id, http=status)
            return
    raise DrillError("Could not confirm reset after three attempts")


def drill(trace, monitor):
    require(all(lab.heartbeat(name) for name in lab.GUESTS), "Both guest heartbeats must answer")
    require(all(serves(name, "primary") for name in (*OTHERS, "voice")), "Unhealthy primary")
    require(not backup_containers(), "Start with no managed backup containers")
    check_others()
    trace.add("primary", url=CLIENT, budget=check_idle(monitor))
    incident_id = None
    last_state = None

    def backup_ready():
        nonlocal incident_id, last_state
        state = get(CONTROL + "/services/voice")
        if state["incident_id"]:
            incident_id = incident_id or state["incident_id"]
            require(state["incident_id"] == incident_id, "Voice incident changed during recovery")
        if state["status"] != last_state:
            trace.add("controller", **state)
            last_state = state["status"]
        require(last_state != "failed", f"Recovery failed: {state['error']}")
        status, body = request(CLIENT, timeout=3)
        if status == 503:
            return False
        require(status == 200, f"Voice client returned {status}")
        if body == {"service_id": "voice", "role": "primary"}:
            return False
        require(body == {"service_id": "voice", "role": "backup"}, "Wrong Voice identity")
        require(last_state == "ready" and state["backup_url"] == "http://127.0.0.1:9101",
                "Controller did not verify the expected backup")
        route = get(GATEWAY + "/routes/voice")
        require(route["incident_id"] == incident_id and route["verified"] and route["role"] == "backup",
                "Gateway did not verify the matching backup")
        trace.add("backup", url=CLIENT, incident_id=incident_id, response=body)
        return True

    def eligible():
        check_others()
        state = get(monitor + "/services/voice")
        require(state["incident_id"] == incident_id, "Monitor lost the active Voice incident")
        if state["return_eligible"]:
            require(state["return_healthy_streak"] >= 5, "Fewer than five healthy samples")
            trace.add("eligible", healthy_checks=state["return_healthy_streak"])
            return True
        return False

    restore = True
    done = Event()
    pool = ThreadPoolExecutor(max_workers=1)
    watcher = pool.submit(watch_others, done)
    try:
        status, _ = request(FAULT, method="POST", timeout=30)
        require(status == 204, f"Fault adapter returned {status}")
        trace.add("primary_stopped", http=status)
        require(not serves("voice", "primary"), "Voice still answers on Ramses")
        wait_until(backup_ready, "Voice did not switch to the backup", 90)
        require(serves("voice", "backup"), "Backup failed its direct identity check")
        containers = backup_containers()
        require([item.split()[0] for item in containers] == ["planb-voice-backup"],
                f"Unexpected backups: {containers}")
        reserved = get(CONTROL + "/budget")["reserved"]
        require(reserved == {"cpu": 1, "ram_mib": 512}, "Unexpected Voice reservation")
        trace.add("backup_confirmed", container="planb-voice-backup", reserved=reserved)
        deploy.start_primaries("voice")
        restore = False
        trace.add("primary_restored")
        wait_until(eligible, "Monitor did not approve return", 60)
        require(get(CLIENT) == {"service_id": "voice", "role": "backup"},
                "Voice switched before approval")
        rearm(trace, monitor, incident_id)
        wait_until(lambda: get(monitor + "/services/voice")["incident_id"] is None,
                   "Monitor did not clear the incident", 30)
        check_others()
        require(not backup_containers() and not serves("voice", "backup"), "Backup remained after reset")
        trace.add("primary_verified", url=CLIENT, budget=check_idle(monitor), backups=[])
        done.set()
        checks = watcher.result()
        require(checks > 0, "No other services were checked")
        trace.add("passed", other_service_checks=checks, misses=0)
    except BaseException as exc:
        trace.add("failed", error=str(exc) or type(exc).__name__)
        try:
            if restore and not serves("voice", "primary"):
                deploy.start_primaries("voice")
                trace.add("primary_restored_after_failure")
            state = get(CONTROL + "/services/voice")
            if incident_id and state["incident_id"] == incident_id:
                wait_until(eligible, "Voice was not eligible for cleanup", 60)
                rearm(trace, monitor, incident_id)
                wait_until(lambda: get(monitor + "/services/voice")["incident_id"] is None,
                           "Monitor did not clear the incident", 30)
            require(not backup_containers(), "A backup is still present after cleanup")
            trace.add("cleanup_complete", budget=check_idle(monitor))
        except Exception as cleanup_error:
            trace.add("cleanup_incomplete", error=str(cleanup_error))
            raise DrillError(f"{exc}; cleanup incomplete: {cleanup_error}") from exc
        raise
    finally:
        done.set()
        pool.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--monitor-port", type=int, default=8001)
    args = parser.parse_args()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    trace = Trace(lab.lab_dir() / "drills" / f"voice-{stamp}.jsonl")
    print(f"Trace: {trace.path}", flush=True)
    drill(trace, f"http://127.0.0.1:{args.monitor_port}")
