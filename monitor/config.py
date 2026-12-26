"""Configuration for the PLAN B Monitor probes and health thresholds."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PROBE_INTERVAL_SECONDS = 2.0
DEFAULT_PROBE_TIMEOUT_SECONDS = 1.0
DEFAULT_SLOW_THRESHOLD_SECONDS = 0.5
DEFAULT_FAILURE_THRESHOLD = 3
DEFAULT_RETURN_HEALTHY_THRESHOLD = 5
DEFAULT_CONTROLLER_URL = "http://127.0.0.1:8000"
DEFAULT_CONTROLLER_TIMEOUT_SECONDS = 2.0
DEFAULT_MONITOR_PORT = 8001

DEFAULT_HEARTBEAT_PORTS = {
    "ramses": 9000,
    "backup": 9100,
}

DEFAULT_PRIMARY_PORTS = {
    "voice": 9001,
    "internet": 9002,
    "sms": 9003,
    "ussd": 9004,
}


@dataclass(frozen=True)
class PrimaryTarget:
    """One Ramses primary service health endpoint."""

    service_id: str
    url: str


@dataclass(frozen=True)
class HeartbeatTarget:
    """One guest Linux heartbeat endpoint (ramses or backup)."""

    site_id: str
    url: str


@dataclass(frozen=True)
class MonitorConfig:
    """All targets and timing thresholds used by the Monitor."""

    primaries: tuple[PrimaryTarget, ...]
    ramses_heartbeat: HeartbeatTarget
    backup_heartbeat: HeartbeatTarget
    probe_interval_seconds: float = DEFAULT_PROBE_INTERVAL_SECONDS
    probe_timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS
    slow_threshold_seconds: float = DEFAULT_SLOW_THRESHOLD_SECONDS
    failure_threshold: int = DEFAULT_FAILURE_THRESHOLD
    return_healthy_threshold: int = DEFAULT_RETURN_HEALTHY_THRESHOLD
    controller_url: str = DEFAULT_CONTROLLER_URL
    controller_timeout_seconds: float = DEFAULT_CONTROLLER_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        if not self.primaries:
            raise ValueError("MonitorConfig requires at least one primary service.")
        if self.probe_interval_seconds <= 0:
            raise ValueError("probe_interval_seconds must be positive.")
        if self.probe_timeout_seconds <= 0:
            raise ValueError("probe_timeout_seconds must be positive.")
        if not (0 < self.slow_threshold_seconds < self.probe_timeout_seconds):
            raise ValueError(
                "slow_threshold_seconds must be greater than 0 and less than probe_timeout_seconds."
            )
        if self.failure_threshold < 1:
            raise ValueError("failure_threshold must be at least 1.")
        if self.return_healthy_threshold < 1:
            raise ValueError("return_healthy_threshold must be at least 1.")
        if self.controller_timeout_seconds <= 0:
            raise ValueError("controller_timeout_seconds must be positive.")


def default_config(host: str = DEFAULT_HOST) -> MonitorConfig:
    """Return the shared-contract Monitor configuration from docs/operations.md."""
    primaries = tuple(
        PrimaryTarget(service_id=service_id, url=f"http://{host}:{port}/health")
        for service_id, port in DEFAULT_PRIMARY_PORTS.items()
    )
    return MonitorConfig(
        primaries=primaries,
        ramses_heartbeat=HeartbeatTarget(
            site_id="ramses",
            url=f"http://{host}:{DEFAULT_HEARTBEAT_PORTS['ramses']}/health",
        ),
        backup_heartbeat=HeartbeatTarget(
            site_id="backup",
            url=f"http://{host}:{DEFAULT_HEARTBEAT_PORTS['backup']}/health",
        ),
    )


def load_config(
    services_path: str | Path | None = None,
    *,
    host: str = DEFAULT_HOST,
) -> MonitorConfig:
    """Load Monitor configuration from a shared services.yaml file, or use defaults."""
    if services_path is None:
        return default_config(host=host)

    path = Path(services_path)
    if not path.exists():
        return default_config(host=host)

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    services_data = data.get("services", {})
    heartbeat_data = data.get("heartbeat_ports", DEFAULT_HEARTBEAT_PORTS)

    primaries = tuple(
        PrimaryTarget(
            service_id=service_id,
            url=f"http://{host}:{cfg['primary_port']}/health",
        )
        for service_id, cfg in services_data.items()
    )
    return MonitorConfig(
        primaries=primaries,
        ramses_heartbeat=HeartbeatTarget(
            site_id="ramses",
            url=f"http://{host}:{heartbeat_data['ramses']}/health",
        ),
        backup_heartbeat=HeartbeatTarget(
            site_id="backup",
            url=f"http://{host}:{heartbeat_data['backup']}/health",
        ),
    )
