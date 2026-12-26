"""The host-side Controller HTTP API."""

import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

from orchestrator.controls import Controls, ResetUnavailable
from orchestrator.dispatcher import (
    WORKER_TIMEOUT,
    Dispatcher,
    IncidentConflict,
    ServiceStatus,
)
from orchestrator.scheduler import Capacity, Incident, Inventory, Scheduler, load_inventory


INVENTORY_PATH = Path(__file__).resolve().parents[1] / "services.yaml"


class IncidentRequest(BaseModel):
    incident_id: UUID
    service_id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")


class BudgetRequest(BaseModel):
    cpu: int = Field(ge=0, strict=True)
    ram_mib: int = Field(ge=0, strict=True)


def create_app(
    inventory: Inventory,
    *,
    scheduler: Scheduler | None = None,
    worker_transport: httpx.AsyncBaseTransport | None = None,
    worker_timeout: float = WORKER_TIMEOUT,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with httpx.AsyncClient(
            transport=worker_transport,
            timeout=worker_timeout,
            trust_env=False,
        ) as client:
            dispatcher = Dispatcher(inventory, scheduler or Scheduler(inventory), client, worker_timeout)
            app.state.dispatcher = dispatcher
            app.state.controls = Controls(inventory, dispatcher, client, worker_timeout=worker_timeout)
            loop = asyncio.create_task(dispatcher.run())
            try:
                yield
            finally:
                loop.cancel()
                with suppress(asyncio.CancelledError):
                    await loop

    app = FastAPI(title="PLAN B Controller", lifespan=lifespan)

    @app.post("/incidents", status_code=202)
    async def accept_incident(request: IncidentRequest) -> IncidentRequest:
        try:
            app.state.dispatcher.submit(Incident(str(request.incident_id), request.service_id))
        except KeyError as exc:
            raise HTTPException(404, "Unknown service.") from exc
        except IncidentConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return request

    @app.get("/services/{service_id}")
    async def service_status(service_id: str) -> ServiceStatus:
        try:
            return replace(app.state.dispatcher.service_status(service_id))
        except KeyError as exc:
            raise HTTPException(404, "Unknown service.") from exc

    @app.get("/budget")
    async def read_budget():
        return app.state.controls.budget()

    @app.put("/budget")
    async def change_budget(request: BudgetRequest):
        try:
            return app.state.controls.set_budget(Capacity(request.cpu, request.ram_mib))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/reset/{service_id}", status_code=204)
    async def reset(service_id: str, request: IncidentRequest) -> Response:
        if service_id != request.service_id:
            raise HTTPException(409, "Service ID in the request does not match the path.")
        try:
            await app.state.controls.reset(Incident(str(request.incident_id), service_id))
        except KeyError as exc:
            raise HTTPException(404, "Unknown service.") from exc
        except IncidentConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ResetUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        return Response(status_code=204)

    return app


def create_default_app() -> FastAPI:
    return create_app(load_inventory(INVENTORY_PATH))


if __name__ == "__main__":
    uvicorn.run(create_default_app(), host="127.0.0.1", port=8000)
