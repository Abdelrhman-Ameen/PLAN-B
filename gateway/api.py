"""Host Gateway HTTP API on port 8080 (Issue #9)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from gateway.router import (
    DEFAULT_GATEWAY_PORT,
    DEFAULT_HOST,
    GatewayRouter,
    RearmFailed,
    RearmRejected,
    UnknownServiceError,
    load_gateway_config,
)

INVENTORY_PATH = Path(__file__).resolve().parents[1] / "services.yaml"


def create_app(
    router: GatewayRouter,
    *,
    run_background_loop: bool = False,
    poll_sleep_seconds: float = 0.5,
) -> FastAPI:
    """Build the FastAPI Gateway serving /app, /routes, and /rearm on port 8080."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.router = router
        task: asyncio.Task[None] | None = None
        if run_background_loop:

            async def _sync_loop() -> None:
                while True:
                    await asyncio.to_thread(router.sync_all)
                    await asyncio.sleep(poll_sleep_seconds)

            task = asyncio.create_task(_sync_loop())
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="PLAN B Gateway", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/app/{service_id}")
    def proxy_app(service_id: str) -> JSONResponse:
        try:
            result = router.forward(service_id)
        except UnknownServiceError as exc:
            raise HTTPException(404, "Unknown service.") from exc
        return JSONResponse(status_code=result.status_code, content=result.body)

    @app.get("/routes/{service_id}")
    def get_route(service_id: str) -> dict[str, Any]:
        try:
            return router.route_state(service_id).to_dict()
        except UnknownServiceError as exc:
            raise HTTPException(404, "Unknown service.") from exc

    @app.post("/rearm/{service_id}")
    def rearm_service(service_id: str) -> dict[str, Any]:
        try:
            return router.rearm(service_id).to_dict()
        except UnknownServiceError as exc:
            raise HTTPException(404, "Unknown service.") from exc
        except RearmRejected as exc:
            raise HTTPException(409, str(exc)) from exc
        except RearmFailed as exc:
            raise HTTPException(503, str(exc)) from exc

    return app


def create_default_app() -> FastAPI:
    config = load_gateway_config(INVENTORY_PATH)
    router = GatewayRouter(config)
    return create_app(router, run_background_loop=True)


if __name__ == "__main__":
    uvicorn.run(create_default_app(), host=DEFAULT_HOST, port=DEFAULT_GATEWAY_PORT)
