import json

import pytest

from orchestrator.site_outage_drill import (
    CONTROLLER, EMPTY, GATEWAY, MONITOR, SERVICES, STAGES, WORKER,
    DrillError, SiteDrill, priority_fixture, require, verify_creates,
)


def check_once(predicate, message, _timeout):
    require(predicate(), message)


class LabReplies:
    def __init__(self):
        self.stage = 0
        self.incidents = {name: f"incident-{name}" for name in SERVICES}
        self.returned = set()
        self.approvals = []
        self.extra_alert = False
        self.launch_queued = False
        self.alerts = [{"code": "SITE_UNREACHABLE", "site_id": "ramses", "service_id": None,
                        "observed_at": "2026-01-01T00:00:00Z"}]
        self.events = []

    def add(self, event, **details):
        self.events.append((event, details))

    def containers(self):
        return [f"planb-{name}-backup container-{name}" for name in STAGES[self.stage][1] if name not in self.returned]

    def request(self, url, data=None, method="GET", timeout=5):
        if url == f"{MONITOR}/alerts":
            return 200, self.alerts * (2 if self.extra_alert else 1)
        if url == f"{CONTROLLER}/budget":
            total, ready, reserved = STAGES[self.stage]
            if self.returned == set(SERVICES):
                reserved = EMPTY
            return 200, {"total": total, "reserved": reserved,
                         "available": {k: total[k] - reserved[k] for k in total},
                         "queue": [{"service_id": name} for name in SERVICES if name not in ready]}
        if url == f"{WORKER}/release" and method == "POST":
            self.returned.add(data["service_id"])
            return 204, None
        name = url.rsplit("/", 1)[1]
        primary = name in self.returned
        ready = name in STAGES[self.stage][1]
        incident = None if primary else self.incidents[name]
        if url.startswith(f"{MONITOR}/services/"):
            return 200, {"incident_id": incident, "accepted": not primary, "return_eligible": not primary}
        if url.startswith(f"{CONTROLLER}/services/"):
            state = "primary" if primary else "ready" if ready or self.launch_queued else "queued"
            return 200, {"incident_id": incident, "status": state}
        if url.startswith(f"{GATEWAY}/app/"):
            if primary or ready:
                return 200, {"service_id": name, "role": "primary" if primary else "backup"}
            return 503, None
        if url.startswith(f"{GATEWAY}/routes/"):
            return 200, {"incident_id": incident, "role": "primary" if primary else "backup", "verified": True}
        if url.startswith(f"{GATEWAY}/rearm/") and method == "POST":
            self.approvals.append(name)
            self.returned.add(name)
            return 503, None  # Controller completed the reset even though the Gateway response failed.
        raise AssertionError(url)


def test_fixture_swaps_the_first_admitted_service():
    default, changed = priority_fixture()["scenarios"]
    assert default["admitted_by_stage"] == [("voice",), ("internet",), ("sms", "ussd")]
    assert changed["admitted_by_stage"] == [("internet",), ("voice",), ("sms", "ussd")]
    assert default["final_reserved"] == changed["final_reserved"] == EMPTY


def test_stage_checks_use_one_site_alert_and_stable_client_routes():
    lab = LabReplies()
    drill = SiteDrill(lab, lab.request, check_once, lab.containers)
    drill.capture_outage()
    assert drill.incidents == lab.incidents
    previous = set()
    for idx, stage in enumerate(STAGES):
        lab.stage = idx
        current = drill.verify_stage(idx + 1, *stage)
        assert previous < current
        previous = current
    assert [name for name, _ in lab.events] == ["outage_detected"] + ["budget_stage_verified"] * 3


def test_drill_rejects_duplicate_alert_and_early_admission():
    lab = LabReplies()
    drill = SiteDrill(lab, lab.request, check_once, lab.containers)
    lab.extra_alert = True
    with pytest.raises(DrillError, match="duplicate Ramses outage alerts"):
        drill.capture_outage()
    lab.extra_alert = False
    drill.capture_outage()
    lab.launch_queued = True
    with pytest.raises(DrillError, match="internet started"):
        drill.verify_stage(1, *STAGES[0])


def test_return_with_lost_response_does_not_reapprove_a_cleared_incident(monkeypatch):
    lab = LabReplies()
    lab.stage = 2
    drill = SiteDrill(lab, lab.request, check_once, lab.containers)
    drill.capture_outage()
    monkeypatch.setattr("orchestrator.site_outage_drill.time.sleep", lambda _seconds: None)
    drill.return_to_primary("voice")
    assert lab.approvals == ["voice"]
    assert lab.events[-1][0] == "primary_return_verified"


def test_failed_run_cleanup_releases_only_recorded_incidents():
    lab = LabReplies()
    lab.stage = 1
    drill = SiteDrill(lab, lab.request, check_once, lab.containers)
    drill.incident("voice")
    assert drill.cleanup() == ["remaining backup containers: ['planb-internet-backup container-internet']"]
    assert lab.returned == {"voice"}


def test_creation_evidence_rejects_a_replaced_duplicate():
    incidents = {name: f"incident-{name}" for name in SERVICES}
    records = [json.dumps({"Actor": {"Attributes": {"planb.service": name, "planb.incident": incident}}})
               for name, incident in incidents.items()]
    assert verify_creates("\n".join(records), incidents) == incidents
    with pytest.raises(DrillError, match="Unexpected backup creation events"):
        verify_creates("\n".join(records + records[:1]), incidents)
