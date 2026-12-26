"""FastAPI server for the PLAN B Operations Dashboard (Issue #21)."""

from __future__ import annotations

import argparse
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from typing import Any

import uvicorn
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from dashboard.backend import (
    ALLOWLISTED_SERVICES,
    BackendActionError,
    DashboardBackend,
    FixtureBackend,
    LiveBackend,
    LiveBackendConfig,
    UnknownPrimaryError,
)

DEFAULT_DASHBOARD_HOST = "127.0.0.1"
DEFAULT_DASHBOARD_PORT = 8090
STATIC_HTML_PATH = Path(__file__).resolve().parent / "static" / "index.html"


class StopRequest(BaseModel):
    confirmed: bool = False


class ReturnRequest(StopRequest):
    incident_id: str


def create_app(backend: DashboardBackend) -> FastAPI:
    """Create the Operations Dashboard FastAPI app wired to a live or fixture backend."""
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            yield
        finally:
            if isinstance(backend, LiveBackend):
                backend.close()

    app = FastAPI(title="PLAN B Operations Dashboard", lifespan=lifespan)
    lock = Lock()
    actions: dict[str, dict] = {}
    stopping: set[str] = set()
    app.state.backend = backend

    def check_idle(service_id: str) -> None:
        # Called under the same lock that reserves the service for the action.
        if service_id in stopping:
            raise HTTPException(409, "Stop already in progress.")
        if actions.get(service_id, {}).get("state") == "running":
            raise HTTPException(409, "Return already in progress.")

    def set_action(name: str, incident: str, state: str, message: str):
        with lock:
            actions[name] = dict(incident_id=incident, state=state, message=message)

    def restore(name: str, incident: str):
        try:
            backend.restore(name, incident, lambda message: set_action(name, incident, "running", message))
        except BackendActionError as exc:
            set_action(name, incident, "error", exc.detail)
        except Exception:
            logging.exception("Return to Ramses failed for %s", name)
            set_action(name, incident, "error", "Return failed. Check the service and Gateway logs.")
        else:
            set_action(name, incident, "done", "Back on Ramses. No backup reserved for this service.")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(STATIC_HTML_PATH.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "mode": backend.mode}

    @app.get("/api/status")
    def api_status() -> dict[str, Any]:
        snapshot = backend.snapshot()
        with lock:
            for svc in snapshot["services"]:
                action = actions.get(svc["service_id"])
                if action and (action["state"] == "running" or
                               (action["state"] == "done" and svc["status"] == "primary") or
                               action["incident_id"] == svc["incident_id"]):
                    svc["return_action"] = action
        return snapshot

    @app.post("/api/return/{service_id}", status_code=202)
    def request_return(service_id: str, request: ReturnRequest, tasks: BackgroundTasks):
        if service_id not in ALLOWLISTED_SERVICES:
            raise HTTPException(404, "Unknown service.")
        if not request.confirmed or not request.incident_id.strip():
            raise HTTPException(400, "Confirm the return for the current incident.")
        with lock:
            check_idle(service_id)
            actions[service_id] = dict(incident_id=request.incident_id, state="running",
                                       message="Checking the current incident")
        tasks.add_task(restore, service_id, request.incident_id)
        return {"service_id": service_id, "message": "Return requested. Follow progress on the service card."}

    @app.post("/api/stop/{service_id}")
    def api_stop(service_id: str, request: StopRequest) -> dict[str, Any]:
        if not request.confirmed:
            raise HTTPException(
                400,
                "Stop request was not confirmed. Confirm in the dialog before stopping a primary.",
            )
        with lock:
            check_idle(service_id)
            stopping.add(service_id)
            actions.pop(service_id, None)
        try:
            return backend.stop_primary(service_id)
        except UnknownPrimaryError as exc:
            raise HTTPException(404, f"Unknown Ramses primary '{service_id}'.") from exc
        except BackendActionError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        finally:
            with lock:
                stopping.discard(service_id)

    return app


def create_default_app() -> FastAPI:
    mode = os.environ.get("PLANB_DASHBOARD_MODE", "live").strip().lower()
    if mode == "fixture":
        return create_app(FixtureBackend())
    return create_app(
        LiveBackend(
            LiveBackendConfig(
                controller_url=os.environ.get("PLANB_CONTROLLER_URL", "http://127.0.0.1:8000"),
                monitor_url=os.environ.get("PLANB_MONITOR_URL", "http://127.0.0.1:8001"),
                gateway_url=os.environ.get("PLANB_GATEWAY_URL", "http://127.0.0.1:8080"),
                fault_adapter_url=os.environ.get(
                    "PLANB_FAULT_ADAPTER_URL", "http://127.0.0.1:8103"
                ),
            )
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the PLAN B Operations Dashboard.")
    parser.add_argument("--fixture", action="store_true", help="Run with in-memory fixture data.")
    parser.add_argument("--host", default=DEFAULT_DASHBOARD_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_DASHBOARD_PORT)
    parser.add_argument("--controller-url", default="http://127.0.0.1:8000")
    parser.add_argument("--monitor-url", default="http://127.0.0.1:8001")
    parser.add_argument("--gateway-url", default="http://127.0.0.1:8080")
    parser.add_argument("--fault-adapter-url", default="http://127.0.0.1:8103")
    args = parser.parse_args()

    backend: DashboardBackend
    if args.fixture or os.environ.get("PLANB_DASHBOARD_MODE", "").strip().lower() == "fixture":
        backend = FixtureBackend()
    else:
        backend = LiveBackend(
            LiveBackendConfig(
                controller_url=args.controller_url,
                monitor_url=args.monitor_url,
                gateway_url=args.gateway_url,
                fault_adapter_url=args.fault_adapter_url,
            )
        )

    uvicorn.run(create_app(backend), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
