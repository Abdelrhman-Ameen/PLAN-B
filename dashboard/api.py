"""FastAPI server for the PLAN B Operations Dashboard (Issue #21)."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from dashboard.backend import (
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


def create_app(backend: DashboardBackend) -> FastAPI:
    """Create the Operations Dashboard FastAPI app wired to a live or fixture backend."""
    app = FastAPI(title="PLAN B Operations Dashboard")
    app.state.backend = backend

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(STATIC_HTML_PATH.read_text(encoding="utf-8"))

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "mode": backend.mode}

    @app.get("/api/status")
    def api_status() -> dict[str, Any]:
        return backend.snapshot()

    @app.post("/api/stop/{service_id}")
    def api_stop(service_id: str, request: StopRequest) -> dict[str, Any]:
        if not request.confirmed:
            raise HTTPException(
                400,
                "Stop request was not confirmed. Confirm in the dialog before stopping a primary.",
            )
        try:
            return backend.stop_primary(service_id)
        except UnknownPrimaryError as exc:
            raise HTTPException(404, f"Unknown Ramses primary '{service_id}'.") from exc
        except BackendActionError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc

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
