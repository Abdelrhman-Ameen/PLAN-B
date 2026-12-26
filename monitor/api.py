"""Host Monitor HTTP API on port 8001 (Issue #5)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException

from monitor.classifier import HealthClassifier
from monitor.config import DEFAULT_HOST, DEFAULT_MONITOR_PORT, load_config
from monitor.notifier import IncidentReporter

INVENTORY_PATH = Path(__file__).resolve().parents[1] / "services.yaml"


def create_app(
    reporter: IncidentReporter,
    *,
    run_background_loop: bool = False,
    poll_sleep_seconds: float = 0.25,
) -> FastAPI:
    """Build the FastAPI app serving active monitoring alerts at GET /alerts."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.reporter = reporter
        task: asyncio.Task[None] | None = None
        if run_background_loop:

            async def _monitor_loop() -> None:
                while True:
                    await asyncio.to_thread(reporter.step)
                    await asyncio.to_thread(reporter.sync_resets)
                    await asyncio.sleep(poll_sleep_seconds)

            task = asyncio.create_task(_monitor_loop())
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="PLAN B Monitor", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/alerts")
    def get_alerts() -> list[dict[str, str | None]]:
        return reporter.active_alerts()

    @app.get("/services/{service_id}")
    def get_service_state(service_id: str) -> dict[str, str | int | bool | None]:
        try:
            state = reporter.service_incident(service_id)
        except KeyError as exc:
            raise HTTPException(404, "Unknown service.") from exc
        return {
            "service_id": state.service_id,
            "incident_id": state.incident_id,
            "accepted": state.accepted,
            "return_healthy_streak": state.return_healthy_streak,
            "return_eligible": state.return_eligible,
            "last_error": state.last_error,
        }

    return app


def create_default_app() -> FastAPI:
    config = load_config(INVENTORY_PATH)
    classifier = HealthClassifier(config)
    reporter = IncidentReporter(classifier)
    return create_app(reporter, run_background_loop=True)


if __name__ == "__main__":
    uvicorn.run(create_default_app(), host=DEFAULT_HOST, port=DEFAULT_MONITOR_PORT)
