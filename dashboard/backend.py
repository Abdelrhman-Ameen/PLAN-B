"""Live and fixture backends for the PLAN B Operations Dashboard (Issue #21)."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol
from uuid import uuid4

import httpx

ALLOWLISTED_SERVICES: tuple[str, ...] = ("voice", "internet", "sms", "ussd")

SERVICE_SPECS: dict[str, dict[str, Any]] = {
    "voice": {"priority": 1, "cpu": 1, "ram_mib": 512, "primary_port": 9001, "backup_port": 9101},
    "internet": {"priority": 2, "cpu": 1, "ram_mib": 1024, "primary_port": 9002, "backup_port": 9102},
    "sms": {"priority": 3, "cpu": 1, "ram_mib": 256, "primary_port": 9003, "backup_port": 9103},
    "ussd": {"priority": 4, "cpu": 1, "ram_mib": 256, "primary_port": 9004, "backup_port": 9104},
}


class UnknownPrimaryError(KeyError):
    """Raised when a stop request targets a service outside the allowlist."""


class BackendActionError(RuntimeError):
    """Raised when the fault adapter rejects or fails to confirm a stop request."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class DashboardBackend(Protocol):
    mode: str

    def snapshot(self) -> dict[str, Any]: ...

    def stop_primary(self, service_id: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class LiveBackendConfig:
    controller_url: str = "http://127.0.0.1:8000"
    monitor_url: str = "http://127.0.0.1:8001"
    gateway_url: str = "http://127.0.0.1:8080"
    fault_adapter_url: str = "http://127.0.0.1:8103"
    read_timeout_seconds: float = 2.5
    stop_timeout_seconds: float = 15.0


class LiveBackend:
    """Reads live JSON from Control, Monitor, and Gateway; sends stops to the Fault Adapter."""

    mode = "live"

    def __init__(
        self,
        config: LiveBackendConfig | None = None,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.config = config or LiveBackendConfig()
        self.http_client = http_client

    def snapshot(self) -> dict[str, Any]:
        errors: list[str] = []
        services: list[dict[str, Any]] = []

        ctrl_base = self.config.controller_url.rstrip("/")
        mon_base = self.config.monitor_url.rstrip("/")
        gw_base = self.config.gateway_url.rstrip("/")

        budget_data, budget_err = self._get_json(f"{ctrl_base}/budget", "Controller budget")
        if budget_err:
            errors.append(budget_err)

        alerts_data, alerts_err = self._get_json(f"{mon_base}/alerts", "Monitor alerts")
        if alerts_err:
            errors.append(alerts_err)
        alerts = alerts_data if isinstance(alerts_data, list) else []

        for service_id in ALLOWLISTED_SERVICES:
            spec = SERVICE_SPECS[service_id]
            ctrl_svc, ctrl_err = self._get_json(
                f"{ctrl_base}/services/{service_id}",
                f"Controller status ({service_id})",
            )
            if ctrl_err:
                errors.append(ctrl_err)

            gw_route, gw_err = self._get_json(
                f"{gw_base}/routes/{service_id}",
                f"Gateway route ({service_id})",
            )
            if gw_err:
                errors.append(gw_err)

            services.append(
                {
                    "service_id": service_id,
                    "priority": spec["priority"],
                    "cpu": spec["cpu"],
                    "ram_mib": spec["ram_mib"],
                    "status": ctrl_svc.get("status", "unknown") if isinstance(ctrl_svc, dict) else "unavailable",
                    "incident_id": (
                        ctrl_svc.get("incident_id")
                        if isinstance(ctrl_svc, dict) and ctrl_svc.get("incident_id")
                        else (gw_route.get("incident_id") if isinstance(gw_route, dict) else None)
                    ),
                    "backup_url": ctrl_svc.get("backup_url") if isinstance(ctrl_svc, dict) else None,
                    "error": ctrl_svc.get("error") if isinstance(ctrl_svc, dict) else None,
                    "route_role": gw_route.get("role", "unknown") if isinstance(gw_route, dict) else "unavailable",
                    "route_verified": gw_route.get("verified", False) if isinstance(gw_route, dict) else False,
                    "target_url": gw_route.get("target_url") if isinstance(gw_route, dict) else None,
                }
            )

        return {
            "mode": self.mode,
            "fetched_at": _utc_iso(),
            "services": services,
            "budget": budget_data
            if isinstance(budget_data, dict)
            else {
                "total": {"cpu": 0, "ram_mib": 0},
                "reserved": {"cpu": 0, "ram_mib": 0},
                "available": {"cpu": 0, "ram_mib": 0},
                "queue": [],
            },
            "alerts": alerts,
            "errors": errors,
        }

    def stop_primary(self, service_id: str) -> dict[str, Any]:
        if service_id not in ALLOWLISTED_SERVICES:
            raise UnknownPrimaryError(service_id)

        url = f"{self.config.fault_adapter_url.rstrip('/')}/lab/stop/{service_id}"
        owns_client = self.http_client is None
        http = self.http_client or httpx.Client(follow_redirects=False, trust_env=False)
        try:
            response = http.post(
                url,
                timeout=self.config.stop_timeout_seconds,
                follow_redirects=False,
            )
        except httpx.TimeoutException as exc:
            raise BackendActionError(504, f"Fault adapter timed out stopping '{service_id}'.") from exc
        except httpx.HTTPError as exc:
            raise BackendActionError(502, f"Fault adapter unreachable when stopping '{service_id}'.") from exc
        finally:
            if owns_client:
                http.close()

        if response.status_code == 204:
            return {
                "ok": True,
                "service_id": service_id,
                "message": f"Stopped Ramses primary '{service_id}'. Refreshing status...",
            }

        detail = f"Fault adapter returned HTTP {response.status_code} for '{service_id}'."
        try:
            body = response.json()
            if isinstance(body, dict) and body.get("detail"):
                detail = str(body["detail"])
        except ValueError:
            pass
        raise BackendActionError(response.status_code, detail)

    def _get_json(self, url: str, label: str) -> tuple[Any, str | None]:
        owns_client = self.http_client is None
        http = self.http_client or httpx.Client(follow_redirects=False, trust_env=False)
        try:
            response = http.get(
                url,
                timeout=self.config.read_timeout_seconds,
                follow_redirects=False,
            )
            if response.status_code != 200:
                return None, f"{label}: HTTP {response.status_code}"
            return response.json(), None
        except httpx.TimeoutException:
            return None, f"{label}: request timed out"
        except (httpx.HTTPError, ValueError):
            return None, f"{label}: backend unreachable or invalid JSON"
        finally:
            if owns_client:
                http.close()


class FixtureBackend:
    """In-memory fixture backend so the Dashboard can run and be tested without VMs or Docker."""

    mode = "fixture"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.total_cpu = 1
        self.total_ram_mib = 1024
        self.simulate_stop_error: str | None = None
        self.alerts: list[dict[str, str | None]] = []
        self._services: dict[str, dict[str, Any]] = {
            name: {
                "service_id": name,
                "priority": SERVICE_SPECS[name]["priority"],
                "cpu": SERVICE_SPECS[name]["cpu"],
                "ram_mib": SERVICE_SPECS[name]["ram_mib"],
                "status": "primary",
                "incident_id": None,
                "backup_url": None,
                "error": None,
                "route_role": "primary",
                "route_verified": True,
                "target_url": f"http://127.0.0.1:{SERVICE_SPECS[name]['primary_port']}",
                "_ticks": 0,
            }
            for name in ALLOWLISTED_SERVICES
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            self._advance_transitions()
            reserved_cpu = 0
            reserved_ram = 0
            queue: list[dict[str, Any]] = []
            services_out: list[dict[str, Any]] = []

            for name in ALLOWLISTED_SERVICES:
                svc = self._services[name]
                if svc["status"] in ("starting", "ready"):
                    reserved_cpu += svc["cpu"]
                    reserved_ram += svc["ram_mib"]
                elif svc["status"] == "queued":
                    queue.append(
                        {
                            "incident_id": svc["incident_id"],
                            "service_id": name,
                            "runtime": "docker",
                            "priority": svc["priority"],
                            "status": "queued",
                            "reason": "waiting_for_capacity",
                        }
                    )

                services_out.append({k: v for k, v in svc.items() if not k.startswith("_")})

            return {
                "mode": self.mode,
                "fetched_at": _utc_iso(),
                "services": services_out,
                "budget": {
                    "total": {"cpu": self.total_cpu, "ram_mib": self.total_ram_mib},
                    "reserved": {"cpu": reserved_cpu, "ram_mib": reserved_ram},
                    "available": {
                        "cpu": max(0, self.total_cpu - reserved_cpu),
                        "ram_mib": max(0, self.total_ram_mib - reserved_ram),
                    },
                    "queue": queue,
                },
                "alerts": list(self.alerts),
                "errors": [],
            }

    def stop_primary(self, service_id: str) -> dict[str, Any]:
        if service_id not in ALLOWLISTED_SERVICES:
            raise UnknownPrimaryError(service_id)

        with self._lock:
            if self.simulate_stop_error is not None:
                raise BackendActionError(503, self.simulate_stop_error)

            svc = self._services[service_id]
            if svc["status"] == "primary":
                svc["incident_id"] = str(uuid4())
                svc["status"] = "queued"
                svc["route_verified"] = False
                svc["_ticks"] = 0

            return {
                "ok": True,
                "service_id": service_id,
                "message": f"[Fixture] Stopped Ramses primary '{service_id}'. Refreshing status...",
            }

    def _advance_transitions(self) -> None:
        """Progress queued/starting fixture services when capacity allows so UI refresh is visible."""
        used_cpu = sum(
            s["cpu"] for s in self._services.values() if s["status"] in ("starting", "ready")
        )
        used_ram = sum(
            s["ram_mib"] for s in self._services.values() if s["status"] in ("starting", "ready")
        )

        ordered = sorted(self._services.values(), key=lambda s: s["priority"])
        for svc in ordered:
            if svc["status"] == "queued":
                svc["_ticks"] += 1
                if (
                    svc["_ticks"] >= 1
                    and used_cpu + svc["cpu"] <= self.total_cpu
                    and used_ram + svc["ram_mib"] <= self.total_ram_mib
                ):
                    svc["status"] = "starting"
                    svc["_ticks"] = 0
                    used_cpu += svc["cpu"]
                    used_ram += svc["ram_mib"]
            elif svc["status"] == "starting":
                svc["_ticks"] += 1
                if svc["_ticks"] >= 1:
                    svc["status"] = "ready"
                    backup_url = f"http://127.0.0.1:{SERVICE_SPECS[svc['service_id']]['backup_port']}"
                    svc["backup_url"] = backup_url
                    svc["route_role"] = "backup"
                    svc["route_verified"] = True
                    svc["target_url"] = backup_url
