"""Health classification logic for PLAN B Monitor (Issue #1)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, replace

import httpx

from monitor.config import MonitorConfig
from monitor.probe import ProbeResult, ProbeStatus, probe_heartbeat, probe_primary


@dataclass(frozen=True)
class Alert:
    """One active or newly emitted monitoring alert."""

    code: str
    site_id: str
    service_id: str | None
    observed_at: float


@dataclass
class EndpointState:
    """Per-endpoint probe tracking kept independently for each service and heartbeat."""

    target_id: str
    kind: str  # "primary" or "heartbeat"
    consecutive_misses: int = 0
    consecutive_healthy: int = 0
    unreachable: bool = False
    slow_warning: bool = False
    last_status: ProbeStatus | None = None
    last_reason: str | None = None
    last_observed_at: float | None = None


@dataclass(frozen=True)
class HealthDecision:
    """Snapshot produced after one probe round."""

    observed_at: float
    recovery_services: tuple[str, ...]
    ramses_heartbeat_reachable: bool
    backup_heartbeat_reachable: bool
    active_alerts: tuple[Alert, ...]
    new_alerts: tuple[Alert, ...]
    warnings: tuple[Alert, ...]
    services: dict[str, EndpointState]
    ramses_heartbeat: EndpointState
    backup_heartbeat: EndpointState


class HealthClassifier:
    """Probes primaries and guest heartbeats on a fixed interval and classifies outages."""

    def __init__(
        self,
        config: MonitorConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
        client: httpx.Client | None = None,
        latency_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.clock = clock
        self.client = client
        self.latency_clock = latency_clock

        self._next_probe_at: float | None = None
        self._service_states: dict[str, EndpointState] = {
            target.service_id: EndpointState(target_id=target.service_id, kind="primary")
            for target in config.primaries
        }
        self._ramses_heartbeat = EndpointState(
            target_id=config.ramses_heartbeat.site_id,
            kind="heartbeat",
        )
        self._backup_heartbeat = EndpointState(
            target_id=config.backup_heartbeat.site_id,
            kind="heartbeat",
        )

        # Track active episode alerts so each outage emits its alert only once.
        self._site_unreachable_alert: Alert | None = None
        self._ramses_heartbeat_alert: Alert | None = None
        self._backup_heartbeat_alert: Alert | None = None

    @property
    def next_probe_at(self) -> float | None:
        return self._next_probe_at

    def is_probe_due(self) -> bool:
        """Return True if the first probe has not run or 2 seconds have elapsed."""
        if self._next_probe_at is None:
            return True
        return self.clock() >= self._next_probe_at

    def step(self) -> HealthDecision | None:
        """Run one probe round if due according to the injected clock; otherwise return None."""
        if not self.is_probe_due():
            return None

        now = self.clock()
        self._next_probe_at = now + self.config.probe_interval_seconds

        primary_results = [
            probe_primary(
                target,
                timeout_seconds=self.config.probe_timeout_seconds,
                slow_threshold_seconds=self.config.slow_threshold_seconds,
                observed_at=now,
                client=self.client,
                latency_clock=self.latency_clock,
            )
            for target in self.config.primaries
        ]
        ramses_hb_result = probe_heartbeat(
            self.config.ramses_heartbeat,
            timeout_seconds=self.config.probe_timeout_seconds,
            slow_threshold_seconds=self.config.slow_threshold_seconds,
            observed_at=now,
            client=self.client,
            latency_clock=self.latency_clock,
        )
        backup_hb_result = probe_heartbeat(
            self.config.backup_heartbeat,
            timeout_seconds=self.config.probe_timeout_seconds,
            slow_threshold_seconds=self.config.slow_threshold_seconds,
            observed_at=now,
            client=self.client,
            latency_clock=self.latency_clock,
        )

        return self.evaluate_round(
            primary_results=primary_results,
            ramses_heartbeat_result=ramses_hb_result,
            backup_heartbeat_result=backup_hb_result,
            observed_at=now,
        )

    def evaluate_round(
        self,
        *,
        primary_results: list[ProbeResult],
        ramses_heartbeat_result: ProbeResult,
        backup_heartbeat_result: ProbeResult,
        observed_at: float,
    ) -> HealthDecision:
        """Update endpoint counters from one round of probe results and classify health."""
        warnings: list[Alert] = []

        for result in primary_results:
            state = self._service_states[result.target_id]
            self._apply_result(state, result)
            if state.slow_warning:
                warnings.append(
                    Alert(
                        code="SLOW_RESPONSE",
                        site_id="ramses",
                        service_id=result.target_id,
                        observed_at=observed_at,
                    )
                )

        self._apply_result(self._ramses_heartbeat, ramses_heartbeat_result)
        if self._ramses_heartbeat.slow_warning:
            warnings.append(
                Alert(
                    code="SLOW_RESPONSE",
                    site_id="ramses",
                    service_id=None,
                    observed_at=observed_at,
                )
            )

        self._apply_result(self._backup_heartbeat, backup_heartbeat_result)
        if self._backup_heartbeat.slow_warning:
            warnings.append(
                Alert(
                    code="SLOW_RESPONSE",
                    site_id="backup",
                    service_id=None,
                    observed_at=observed_at,
                )
            )

        # Only primary services ever qualify for backup recovery — never heartbeats.
        recovery_services = tuple(
            target.service_id
            for target in self.config.primaries
            if self._service_states[target.service_id].unreachable
        )

        all_primaries_down = len(recovery_services) == len(self.config.primaries)
        ramses_hb_down = self._ramses_heartbeat.unreachable
        backup_hb_down = self._backup_heartbeat.unreachable

        new_alerts: list[Alert] = []

        # Case 4: All four primaries AND Ramses heartbeat unreachable -> emit SITE_UNREACHABLE once.
        if all_primaries_down and ramses_hb_down:
            if self._site_unreachable_alert is None:
                self._site_unreachable_alert = Alert(
                    code="SITE_UNREACHABLE",
                    site_id="ramses",
                    service_id=None,
                    observed_at=observed_at,
                )
                new_alerts.append(self._site_unreachable_alert)
        else:
            self._site_unreachable_alert = None

        # Case 2: Ramses heartbeat unreachable -> alert on heartbeat loss (never triggers recovery).
        if ramses_hb_down:
            if self._ramses_heartbeat_alert is None:
                self._ramses_heartbeat_alert = Alert(
                    code="RAMSES_HEARTBEAT_LOST",
                    site_id="ramses",
                    service_id=None,
                    observed_at=observed_at,
                )
                new_alerts.append(self._ramses_heartbeat_alert)
        else:
            self._ramses_heartbeat_alert = None

        # Case 5: Backup heartbeat unreachable -> warning/alert only (never triggers recovery).
        if backup_hb_down:
            if self._backup_heartbeat_alert is None:
                self._backup_heartbeat_alert = Alert(
                    code="BACKUP_HEARTBEAT_LOST",
                    site_id="backup",
                    service_id=None,
                    observed_at=observed_at,
                )
                new_alerts.append(self._backup_heartbeat_alert)
        else:
            self._backup_heartbeat_alert = None

        active_alerts = tuple(
            alert
            for alert in (
                self._site_unreachable_alert,
                self._ramses_heartbeat_alert,
                self._backup_heartbeat_alert,
            )
            if alert is not None
        )

        return HealthDecision(
            observed_at=observed_at,
            recovery_services=recovery_services,
            ramses_heartbeat_reachable=not ramses_hb_down,
            backup_heartbeat_reachable=not backup_hb_down,
            active_alerts=active_alerts,
            new_alerts=tuple(new_alerts),
            warnings=tuple(warnings),
            services={name: replace(state) for name, state in self._service_states.items()},
            ramses_heartbeat=replace(self._ramses_heartbeat),
            backup_heartbeat=replace(self._backup_heartbeat),
        )

    def _apply_result(self, state: EndpointState, result: ProbeResult) -> None:
        """Update one endpoint's consecutive miss and warning counters."""
        state.last_status = result.status
        state.last_reason = result.reason
        state.last_observed_at = result.observed_at

        if result.status is ProbeStatus.MISS:
            state.consecutive_misses += 1
            state.consecutive_healthy = 0
            state.slow_warning = False
            if state.consecutive_misses >= self.config.failure_threshold:
                state.unreachable = True
            return

        # Both HEALTHY and SLOW reset consecutive misses and mark the endpoint reachable.
        state.consecutive_misses = 0
        state.consecutive_healthy += 1
        state.unreachable = False
        state.slow_warning = result.status is ProbeStatus.SLOW
