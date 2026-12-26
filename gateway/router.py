"""Client routing, independent target verification, and safe failback (Issue #9)."""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import yaml

DEFAULT_HOST = "127.0.0.1"
DEFAULT_GATEWAY_PORT = 8080
DEFAULT_CONTROLLER_URL = "http://127.0.0.1:8000"
DEFAULT_MONITOR_URL = "http://127.0.0.1:8001"
DEFAULT_REQUEST_TIMEOUT_SECONDS = 2.0
DEFAULT_RESET_TIMEOUT_SECONDS = 65.0

DEFAULT_SERVICE_PORTS: dict[str, tuple[int, int]] = {
    "voice": (9001, 9101),
    "internet": (9002, 9102),
    "sms": (9003, 9103),
    "ussd": (9004, 9104),
}


class UnknownServiceError(KeyError):
    """Raised when a request targets a service_id outside the Gateway inventory."""


class RearmRejected(RuntimeError):
    """Raised when failback is not allowed yet (e.g. fewer than 5 healthy checks)."""


class RearmFailed(RuntimeError):
    """Raised when primary verification or Controller reset fails during failback."""


@dataclass(frozen=True)
class ServiceRouteTarget:
    """Fixed primary and host-forwarded backup URLs for one service."""

    service_id: str
    primary_url: str
    backup_url: str


@dataclass(frozen=True)
class GatewayConfig:
    """Gateway inventory and upstream Control / Monitor URLs."""

    services: tuple[ServiceRouteTarget, ...]
    controller_url: str = DEFAULT_CONTROLLER_URL
    monitor_url: str = DEFAULT_MONITOR_URL
    request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS
    reset_timeout_seconds: float = DEFAULT_RESET_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        if not self.services:
            raise ValueError("GatewayConfig requires at least one service.")
        if self.request_timeout_seconds <= 0:
            raise ValueError("request_timeout_seconds must be positive.")
        if self.reset_timeout_seconds <= 0:
            raise ValueError("reset_timeout_seconds must be positive.")


@dataclass
class RouteState:
    """Live routing state for one service (served at GET /routes/{service_id})."""

    service_id: str
    incident_id: str | None
    role: str  # "primary" or "backup"
    verified: bool
    target_url: str

    def to_dict(self) -> dict[str, str | bool | None]:
        return {
            "service_id": self.service_id,
            "incident_id": self.incident_id,
            "role": self.role,
            "verified": self.verified,
            "target_url": self.target_url,
        }


@dataclass(frozen=True)
class ProxyResponse:
    """Response returned to clients calling GET /app/{service_id}."""

    status_code: int
    body: dict[str, Any]


def default_gateway_config(host: str = DEFAULT_HOST) -> GatewayConfig:
    """Return the shared-contract Gateway config from docs/operations.md."""
    services = tuple(
        ServiceRouteTarget(
            service_id=service_id,
            primary_url=f"http://{host}:{primary_port}",
            backup_url=f"http://{host}:{backup_port}",
        )
        for service_id, (primary_port, backup_port) in DEFAULT_SERVICE_PORTS.items()
    )
    return GatewayConfig(services=services)


def load_gateway_config(
    services_path: str | Path | None = None,
    *,
    host: str = DEFAULT_HOST,
) -> GatewayConfig:
    """Load Gateway service URLs from services.yaml, or fall back to defaults."""
    if services_path is None:
        return default_gateway_config(host=host)

    path = Path(services_path)
    if not path.exists():
        return default_gateway_config(host=host)

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    services_data = data.get("services", {})
    services = tuple(
        ServiceRouteTarget(
            service_id=service_id,
            primary_url=f"http://{host}:{cfg['primary_port']}",
            backup_url=f"http://{host}:{cfg['backup_port']}",
        )
        for service_id, cfg in services_data.items()
    )
    return GatewayConfig(services=services)


def _canonical_base_url(url: str) -> str | None:
    """Normalize an HTTP origin URL; return None if it has extra paths, queries, or invalid scheme."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    return f"{parts.scheme}://{parts.netloc}"


def verify_target(
    base_url: str,
    *,
    service_id: str,
    expected_role: str,
    timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    client: httpx.Client | None = None,
) -> bool:
    """Independently check /health and / without redirects for matching service_id and role."""
    canonical = _canonical_base_url(base_url)
    if canonical is None:
        return False

    owns_client = client is None
    http = client or httpx.Client(follow_redirects=False, trust_env=False)
    try:
        for path in ("/health", "/"):
            response = http.get(
                f"{canonical}{path}",
                timeout=timeout_seconds,
                follow_redirects=False,
            )
            if response.status_code != 200:
                return False
            payload = response.json()
            if (
                not isinstance(payload, dict)
                or payload.get("service_id") != service_id
                or payload.get("role") != expected_role
            ):
                return False
    except (httpx.HTTPError, ValueError):
        return False
    finally:
        if owns_client:
            http.close()

    return True


class GatewayRouter:
    """Routes each service independently between primary and verified backup."""

    def __init__(
        self,
        config: GatewayConfig,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.config = config
        self.http_client = http_client
        self._lock = threading.RLock()
        self._rearming: set[str] = set()
        self._reset_incidents: set[str] = set()
        self._targets: dict[str, ServiceRouteTarget] = {
            target.service_id: target for target in config.services
        }
        self._routes: dict[str, RouteState] = {
            target.service_id: RouteState(
                service_id=target.service_id,
                incident_id=None,
                role="primary",
                verified=False,
                target_url=target.primary_url,
            )
            for target in config.services
        }

    def route_state(self, service_id: str) -> RouteState:
        """Return a copy of one service's current route state."""
        with self._lock:
            if service_id not in self._routes:
                raise UnknownServiceError(service_id)
            return replace(self._routes[service_id])

    def all_routes(self) -> dict[str, RouteState]:
        """Return copies of all services' route states."""
        with self._lock:
            return {name: replace(state) for name, state in self._routes.items()}

    def sync_all(self) -> dict[str, RouteState]:
        """Poll Control for every service and switch each verified ready backup independently."""
        for service_id in self._targets:
            self.sync_service(service_id)
        return self.all_routes()

    def sync_service(self, service_id: str) -> RouteState:
        """Poll Control GET /services/{service_id} and switch only after independent verification."""
        if service_id not in self._targets:
            raise UnknownServiceError(service_id)

        target = self._targets[service_id]
        controller_info = self._fetch_controller_service(service_id)
        if controller_info is None:
            return self.route_state(service_id)

        status = controller_info.get("status")
        incident_id = controller_info.get("incident_id")
        reported_backup_url = controller_info.get("backup_url")

        # Self-heal: if Control already finished reset while Gateway kept a stale incident_id
        # on a primary route (e.g. after a dropped 204 response), clear the stale ID.
        if status == "primary" and incident_id is None:
            with self._lock:
                state = self._routes[service_id]
                if (
                    service_id not in self._rearming
                    and state.role == "primary"
                    and state.incident_id is not None
                ):
                    self._reset_incidents.add(state.incident_id)
                    state.incident_id = None
                return replace(state)

        if status != "ready" or not incident_id or not isinstance(reported_backup_url, str):
            return self.route_state(service_id)

        # Validate UUID format.
        try:
            canonical_incident = str(UUID(str(incident_id)))
        except ValueError:
            return self.route_state(service_id)

        # Skip backup switch if this service is rearming, already reset, or awaiting reset on primary.
        with self._lock:
            current = replace(self._routes[service_id])
            if (
                service_id in self._rearming
                or canonical_incident in self._reset_incidents
                or (
                    current.role == "primary"
                    and current.incident_id == canonical_incident
                    and current.verified
                )
            ):
                return current

        # Reject any unexpected, malformed, or wrong-service backup URL.
        expected_backup = _canonical_base_url(target.backup_url)
        actual_backup = _canonical_base_url(reported_backup_url)
        if expected_backup is None or actual_backup != expected_backup:
            return current

        # Independently verify backup health and identity without redirects before switching.
        if not verify_target(
            expected_backup,
            service_id=service_id,
            expected_role="backup",
            timeout_seconds=self.config.request_timeout_seconds,
            client=self.http_client,
        ):
            return current

        # Re-check under the lock so an approved /rearm that ran during verify_target is never undone.
        with self._lock:
            state = self._routes[service_id]
            if (
                service_id in self._rearming
                or canonical_incident in self._reset_incidents
                or (
                    state.role == "primary"
                    and state.incident_id == canonical_incident
                    and state.verified
                )
            ):
                return replace(state)
            state.incident_id = canonical_incident
            state.role = "backup"
            state.verified = True
            state.target_url = expected_backup
            return replace(state)

    def forward(self, service_id: str) -> ProxyResponse:
        """Forward GET /app/{service_id} to the active verified target, or return HTTP 503."""
        if service_id not in self._targets:
            raise UnknownServiceError(service_id)

        state = self.route_state(service_id)
        response = self._call_active_target(state)
        if response is not None:
            with self._lock:
                self._routes[service_id].verified = True
            return response

        # Active route failed -> mark unverified; if on primary, check if a verified backup is ready.
        with self._lock:
            self._routes[service_id].verified = False

        if state.role == "primary":
            updated = self.sync_service(service_id)
            if updated.role == "backup" and updated.verified:
                backup_response = self._call_active_target(updated)
                if backup_response is not None:
                    return backup_response
                with self._lock:
                    self._routes[service_id].verified = False

        return ProxyResponse(
            status_code=503,
            body={"error": "No usable route available.", "service_id": service_id},
        )

    def rearm(self, service_id: str) -> RouteState:
        """Operator-approved failback: check 5 healthy samples, verify primary, then reset Control."""
        if service_id not in self._targets:
            raise UnknownServiceError(service_id)

        with self._lock:
            if service_id in self._rearming:
                raise RearmRejected(f"Return is already in progress for '{service_id}'.")
            self._rearming.add(service_id)

        try:
            return self._rearm_locked(service_id)
        finally:
            with self._lock:
                self._rearming.discard(service_id)

    def _rearm_locked(self, service_id: str) -> RouteState:
        target = self._targets[service_id]
        state = self.route_state(service_id)
        active_incident_id = state.incident_id

        # If already on verified primary with a lingering incident_id, check if Control already reset.
        if state.role == "primary" and state.verified and active_incident_id is not None:
            ctrl_info = self._fetch_controller_service(service_id)
            if (
                ctrl_info is not None
                and ctrl_info.get("status") == "primary"
                and ctrl_info.get("incident_id") is None
            ):
                with self._lock:
                    self._reset_incidents.add(active_incident_id)
                    route = self._routes[service_id]
                    route.incident_id = None
                    return replace(route)

        # If Gateway hasn't switched yet (e.g. queued/failed incident), check Control for active ID.
        if active_incident_id is None:
            ctrl_info = self._fetch_controller_service(service_id)
            if ctrl_info and ctrl_info.get("incident_id"):
                active_incident_id = str(ctrl_info["incident_id"])
            else:
                raise RearmRejected(f"Service '{service_id}' has no active incident to rearm.")

        # 1. Require 5 consecutive healthy direct primary samples from Monitor.
        monitor_info = self._fetch_monitor_service(service_id)
        if (
            monitor_info is None
            or monitor_info.get("return_eligible") is not True
            or (
                monitor_info.get("incident_id") is not None
                and monitor_info.get("incident_id") != active_incident_id
            )
        ):
            raise RearmRejected(
                f"Service '{service_id}' is not eligible for return (requires 5 healthy samples)."
            )

        # 2. Verify live primary health and identity directly (no redirects).
        primary_ok = verify_target(
            target.primary_url,
            service_id=service_id,
            expected_role="primary",
            timeout_seconds=self.config.request_timeout_seconds,
            client=self.http_client,
        )
        if not primary_ok:
            # Safety net: restore/keep healthy backup route and NEVER request backup release!
            backup_ok = verify_target(
                target.backup_url,
                service_id=service_id,
                expected_role="backup",
                timeout_seconds=self.config.request_timeout_seconds,
                client=self.http_client,
            )
            with self._lock:
                route = self._routes[service_id]
                route.incident_id = active_incident_id
                if backup_ok or state.role == "backup":
                    route.role = "backup"
                    route.target_url = target.backup_url
                    route.verified = backup_ok
                else:
                    route.verified = False
            raise RearmFailed(
                f"Primary verification failed for '{service_id}'; backup route preserved."
            )

        # 3. Switch route to verified primary BEFORE calling Control reset so Control's
        #    GET /routes/{service_id} verification succeeds with the matching incident_id.
        with self._lock:
            route = self._routes[service_id]
            route.incident_id = active_incident_id
            route.role = "primary"
            route.target_url = target.primary_url
            route.verified = True

        # 4. Request Controller reset to release the backup container and free resources.
        reset_status = self._post_controller_reset(service_id, active_incident_id)
        if reset_status == 204:
            with self._lock:
                self._reset_incidents.add(active_incident_id)
                route = self._routes[service_id]
                route.incident_id = None
                route.role = "primary"
                route.target_url = target.primary_url
                route.verified = True
                return replace(route)

        if reset_status == 409:
            raise RearmRejected(
                f"Controller rejected reset for '{service_id}' (HTTP 409); retry when ready."
            )

        raise RearmFailed(
            f"Controller reset failed for '{service_id}' (status={reset_status}); retry with same incident."
        )

    def _call_active_target(self, state: RouteState) -> ProxyResponse | None:
        canonical = _canonical_base_url(state.target_url)
        if canonical is None:
            return None

        owns_client = self.http_client is None
        http = self.http_client or httpx.Client(follow_redirects=False, trust_env=False)
        try:
            response = http.get(
                f"{canonical}/",
                timeout=self.config.request_timeout_seconds,
                follow_redirects=False,
            )
            if response.status_code != 200:
                return None
            payload = response.json()
            if (
                not isinstance(payload, dict)
                or payload.get("service_id") != state.service_id
                or payload.get("role") != state.role
            ):
                return None
            return ProxyResponse(status_code=200, body=payload)
        except (httpx.HTTPError, ValueError):
            return None
        finally:
            if owns_client:
                http.close()

    def _fetch_controller_service(self, service_id: str) -> dict[str, Any] | None:
        url = f"{self.config.controller_url.rstrip('/')}/services/{service_id}"
        return self._get_json(url)

    def _fetch_monitor_service(self, service_id: str) -> dict[str, Any] | None:
        url = f"{self.config.monitor_url.rstrip('/')}/services/{service_id}"
        return self._get_json(url)

    def _get_json(self, url: str) -> dict[str, Any] | None:
        owns_client = self.http_client is None
        http = self.http_client or httpx.Client(follow_redirects=False, trust_env=False)
        try:
            response = http.get(
                url,
                timeout=self.config.request_timeout_seconds,
                follow_redirects=False,
            )
            if response.status_code != 200:
                return None
            payload = response.json()
            return payload if isinstance(payload, dict) else None
        except (httpx.HTTPError, ValueError):
            return None
        finally:
            if owns_client:
                http.close()

    def _post_controller_reset(self, service_id: str, incident_id: str) -> int | None:
        url = f"{self.config.controller_url.rstrip('/')}/reset/{service_id}"
        body = {"incident_id": incident_id, "service_id": service_id}
        owns_client = self.http_client is None
        http = self.http_client or httpx.Client(follow_redirects=False, trust_env=False)
        try:
            response = http.post(
                url,
                json=body,
                timeout=self.config.reset_timeout_seconds,
                follow_redirects=False,
            )
            return response.status_code
        except httpx.HTTPError:
            return None
        finally:
            if owns_client:
                http.close()
