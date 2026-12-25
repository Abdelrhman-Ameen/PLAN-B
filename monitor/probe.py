"""HTTP health probes for Ramses primaries and guest Linux heartbeats."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

import httpx

from monitor.config import (
    DEFAULT_PROBE_TIMEOUT_SECONDS,
    DEFAULT_SLOW_THRESHOLD_SECONDS,
    HeartbeatTarget,
    PrimaryTarget,
)


class ProbeStatus(str, Enum):
    """Result grade for a single health check."""

    HEALTHY = "healthy"
    SLOW = "slow"
    MISS = "miss"


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of probing one primary service or one guest heartbeat."""

    target_id: str
    kind: str  # "primary" or "heartbeat"
    status: ProbeStatus
    observed_at: float
    latency_seconds: float
    reason: str | None = None


def _fetch_health_json(
    url: str,
    *,
    timeout_seconds: float,
    client: httpx.Client | None,
    latency_clock: Callable[[], float],
) -> tuple[dict[str, Any] | None, float, str | None]:
    """Send one GET request without redirects and return (json_body, latency, error_reason)."""
    start = latency_clock()
    owns_client = client is None
    http = client or httpx.Client(follow_redirects=False, trust_env=False)

    try:
        response = http.get(url, timeout=timeout_seconds, follow_redirects=False)
    except httpx.TimeoutException:
        return None, latency_clock() - start, "timeout"
    except httpx.HTTPError:
        return None, latency_clock() - start, "connection_error"
    finally:
        if owns_client:
            http.close()

    latency = latency_clock() - start
    if latency >= timeout_seconds:
        return None, latency, "timeout"

    if response.status_code != 200:
        return None, latency, f"status_{response.status_code}"

    try:
        payload = response.json()
    except ValueError:
        return None, latency, "invalid_json"

    if not isinstance(payload, dict):
        return None, latency, "invalid_json"

    return payload, latency, None


def _grade_valid_response(
    *,
    target_id: str,
    kind: str,
    observed_at: float,
    latency: float,
    slow_threshold_seconds: float,
) -> ProbeResult:
    """Classify a valid 200 JSON response as HEALTHY or SLOW."""
    if latency >= slow_threshold_seconds:
        return ProbeResult(
            target_id=target_id,
            kind=kind,
            status=ProbeStatus.SLOW,
            observed_at=observed_at,
            latency_seconds=latency,
            reason="slow_response",
        )
    return ProbeResult(
        target_id=target_id,
        kind=kind,
        status=ProbeStatus.HEALTHY,
        observed_at=observed_at,
        latency_seconds=latency,
    )


def probe_primary(
    target: PrimaryTarget,
    *,
    timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    slow_threshold_seconds: float = DEFAULT_SLOW_THRESHOLD_SECONDS,
    observed_at: float = 0.0,
    client: httpx.Client | None = None,
    latency_clock: Callable[[], float] = time.monotonic,
) -> ProbeResult:
    """Probe one Ramses primary service and verify its service_id and role."""
    payload, latency, error = _fetch_health_json(
        target.url,
        timeout_seconds=timeout_seconds,
        client=client,
        latency_clock=latency_clock,
    )
    if error is not None or payload is None:
        return ProbeResult(
            target_id=target.service_id,
            kind="primary",
            status=ProbeStatus.MISS,
            observed_at=observed_at,
            latency_seconds=latency,
            reason=error,
        )

    if payload.get("service_id") != target.service_id or payload.get("role") != "primary":
        return ProbeResult(
            target_id=target.service_id,
            kind="primary",
            status=ProbeStatus.MISS,
            observed_at=observed_at,
            latency_seconds=latency,
            reason="wrong_identity",
        )

    return _grade_valid_response(
        target_id=target.service_id,
        kind="primary",
        observed_at=observed_at,
        latency=latency,
        slow_threshold_seconds=slow_threshold_seconds,
    )


def probe_heartbeat(
    target: HeartbeatTarget,
    *,
    timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    slow_threshold_seconds: float = DEFAULT_SLOW_THRESHOLD_SECONDS,
    observed_at: float = 0.0,
    client: httpx.Client | None = None,
    latency_clock: Callable[[], float] = time.monotonic,
) -> ProbeResult:
    """Probe one Linux guest heartbeat endpoint and verify its site_id."""
    payload, latency, error = _fetch_health_json(
        target.url,
        timeout_seconds=timeout_seconds,
        client=client,
        latency_clock=latency_clock,
    )
    if error is not None or payload is None:
        return ProbeResult(
            target_id=target.site_id,
            kind="heartbeat",
            status=ProbeStatus.MISS,
            observed_at=observed_at,
            latency_seconds=latency,
            reason=error,
        )

    if payload.get("site_id") != target.site_id:
        return ProbeResult(
            target_id=target.site_id,
            kind="heartbeat",
            status=ProbeStatus.MISS,
            observed_at=observed_at,
            latency_seconds=latency,
            reason="wrong_identity",
        )

    return _grade_valid_response(
        target_id=target.site_id,
        kind="heartbeat",
        observed_at=observed_at,
        latency=latency,
        slow_threshold_seconds=slow_threshold_seconds,
    )
