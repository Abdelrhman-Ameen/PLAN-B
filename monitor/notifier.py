"""Incident notifier and return-eligibility tracking for PLAN B Monitor (Issue #5)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from uuid import UUID, uuid4

import httpx

from monitor.classifier import Alert, HealthClassifier, HealthDecision
from monitor.probe import ProbeStatus


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class PublishedAlert:
    """Alert object matching the shared GET /alerts contract on port 8001."""

    code: str
    site_id: str
    service_id: str | None
    observed_at: str

    def to_dict(self) -> dict[str, str | None]:
        return {
            "code": self.code,
            "site_id": self.site_id,
            "service_id": self.service_id,
            "observed_at": self.observed_at,
        }


@dataclass
class ServiceIncidentState:
    """Tracks one primary service's active incident, delivery, and failback readiness."""

    service_id: str
    incident_id: str | None = None
    accepted: bool = False
    return_healthy_streak: int = 0
    return_eligible: bool = False
    last_error: str | None = None


@dataclass(frozen=True)
class MonitorStepResult:
    """Combined output of one monitor probe + incident notification round."""

    decision: HealthDecision
    incidents: dict[str, ServiceIncidentState]
    alerts: tuple[PublishedAlert, ...]


class IncidentReporter:
    """Connects HealthClassifier (#1) to the Controller API and active alerts (#5)."""

    def __init__(
        self,
        classifier: HealthClassifier,
        *,
        controller_client: httpx.Client | None = None,
        id_factory: Callable[[], str] = lambda: str(uuid4()),
        wall_clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.classifier = classifier
        self.config = classifier.config
        self.controller_client = controller_client
        self.id_factory = id_factory
        self.wall_clock = wall_clock

        self._incidents: dict[str, ServiceIncidentState] = {
            target.service_id: ServiceIncidentState(service_id=target.service_id)
            for target in self.config.primaries
        }
        # Keep the original UTC timestamp when each active alert episode began.
        self._alert_timestamps: dict[tuple[str, str, str | None, float], str] = {}
        self._published_alerts: tuple[PublishedAlert, ...] = ()

    def service_incident(self, service_id: str) -> ServiceIncidentState:
        """Return a copy of one service's current incident & return-eligibility state."""
        return replace(self._incidents[service_id])

    def all_incidents(self) -> dict[str, ServiceIncidentState]:
        """Return a copy of all primary services' incident states."""
        return {name: replace(state) for name, state in self._incidents.items()}

    def active_alerts(self) -> list[dict[str, str | None]]:
        """Return currently active alerts formatted for GET /alerts on port 8001."""
        return [alert.to_dict() for alert in self._published_alerts]

    def step(self) -> MonitorStepResult | None:
        """Run one probe round (if due), send pending incidents, and update alerts."""
        decision = self.classifier.step()
        if decision is None:
            return None

        now_iso = _format_utc(self.wall_clock())
        self._refresh_alerts(decision, now_iso)

        # Only primary services ever produce incidents; heartbeats are strictly alerts.
        for target in self.config.primaries:
            service_id = target.service_id
            endpoint = decision.services[service_id]
            state = self._incidents[service_id]

            if service_id in decision.recovery_services:
                # Service reached 3 consecutive misses -> open one incident if not active.
                state.return_healthy_streak = 0
                state.return_eligible = False
                if state.incident_id is None:
                    state.incident_id = self._new_validated_incident_id()
                    state.accepted = False
                    state.last_error = None
            elif endpoint.last_status is ProbeStatus.MISS:
                # Any miss breaks the 5-consecutive-healthy-samples streak for return.
                state.return_healthy_streak = 0
                state.return_eligible = False
            elif state.incident_id is not None:
                # Direct healthy (or slow 200) primary sample while an outage is active.
                state.return_healthy_streak += 1
                if state.return_healthy_streak >= self.config.return_healthy_threshold:
                    state.return_eligible = True

            # Send (or retry with the exact same incident_id) until Controller replies 202.
            if state.incident_id is not None and not state.accepted:
                self._send_incident(state)

        return MonitorStepResult(
            decision=decision,
            incidents=self.all_incidents(),
            alerts=self._published_alerts,
        )

    def confirm_reset(self, service_id: str, incident_id: str) -> bool:
        """Rearm a service after confirmed Controller reset for its active incident."""
        state = self._incidents[service_id]
        if state.incident_id is None or state.incident_id != incident_id:
            return False

        state.incident_id = None
        state.accepted = False
        state.return_healthy_streak = 0
        state.return_eligible = False
        state.last_error = None
        return True

    def sync_resets(self) -> list[str]:
        """Poll Controller GET /services/{service_id} and rearm any service confirmed back to primary."""
        rearmed: list[str] = []
        base_url = self.config.controller_url.rstrip("/")

        for service_id, state in self._incidents.items():
            if state.incident_id is None or not state.accepted:
                continue

            owns_client = self.controller_client is None
            http = self.controller_client or httpx.Client(
                follow_redirects=False,
                trust_env=False,
            )
            try:
                response = http.get(
                    f"{base_url}/services/{service_id}",
                    timeout=self.config.controller_timeout_seconds,
                    follow_redirects=False,
                )
            except httpx.HTTPError:
                continue
            finally:
                if owns_client:
                    http.close()

            if response.status_code != 200:
                continue
            try:
                payload = response.json()
            except ValueError:
                continue

            # Controller sets status back to "primary" (and clears incident_id) after reset.
            if (
                isinstance(payload, dict)
                and payload.get("service_id") == service_id
                and payload.get("status") == "primary"
                and payload.get("incident_id") is None
            ):
                if self.confirm_reset(service_id, state.incident_id):
                    rearmed.append(service_id)

        return rearmed

    def _new_validated_incident_id(self) -> str:
        """Generate and validate a canonical UUID string for Controller POST /incidents."""
        raw = self.id_factory()
        return str(UUID(str(raw)))

    def _send_incident(self, state: ServiceIncidentState) -> bool:
        """POST one incident to Controller; keep the same incident_id on failure to retry."""
        assert state.incident_id is not None
        url = f"{self.config.controller_url.rstrip('/')}/incidents"
        body = {
            "incident_id": state.incident_id,
            "service_id": state.service_id,
        }

        owns_client = self.controller_client is None
        http = self.controller_client or httpx.Client(
            follow_redirects=False,
            trust_env=False,
        )
        try:
            response = http.post(
                url,
                json=body,
                timeout=self.config.controller_timeout_seconds,
                follow_redirects=False,
            )
        except httpx.TimeoutException:
            state.last_error = "controller_timeout"
            return False
        except httpx.HTTPError:
            state.last_error = "controller_unreachable"
            return False
        finally:
            if owns_client:
                http.close()

        if response.status_code != 202:
            state.last_error = f"controller_status_{response.status_code}"
            return False

        try:
            reply = response.json()
        except ValueError:
            state.last_error = "invalid_controller_json"
            return False

        if (
            not isinstance(reply, dict)
            or reply.get("incident_id") != state.incident_id
            or reply.get("service_id") != state.service_id
        ):
            state.last_error = "mismatched_controller_reply"
            return False

        state.accepted = True
        state.last_error = None
        return True

    def _refresh_alerts(self, decision: HealthDecision, now_iso: str) -> None:
        """Convert active classifier alerts and slow warnings into shared GET /alerts records."""
        combined: list[Alert] = [*decision.active_alerts, *decision.warnings]
        current_keys: set[tuple[str, str, str | None, float]] = set()
        published: list[PublishedAlert] = []

        for alert in combined:
            key = (alert.code, alert.site_id, alert.service_id, alert.observed_at)
            current_keys.add(key)
            timestamp = self._alert_timestamps.setdefault(key, now_iso)
            published.append(
                PublishedAlert(
                    code=alert.code,
                    site_id=alert.site_id,
                    service_id=alert.service_id,
                    observed_at=timestamp,
                )
            )

        # Drop timestamps for alerts that have cleared.
        self._alert_timestamps = {
            key: ts for key, ts in self._alert_timestamps.items() if key in current_keys
        }
        self._published_alerts = tuple(published)
