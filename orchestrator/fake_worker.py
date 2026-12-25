"""A local worker fixture that simulates a delayed, successful recovery."""

import asyncio

import uvicorn
from fastapi import FastAPI, HTTPException

from orchestrator.api import INVENTORY_PATH, IncidentRequest
from orchestrator.scheduler import Inventory, load_inventory


def create_fake_worker(inventory: Inventory, *, delay_seconds: float = 2.0) -> FastAPI:
    app = FastAPI(title="PLAN B Fake Recovery Worker")

    @app.post("/recover")
    async def recover(incident: IncidentRequest):
        service = inventory.services.get(incident.service_id)
        if service is None:
            raise HTTPException(404, "Unknown service.")
        await asyncio.sleep(delay_seconds)
        return {
            "incident_id": str(incident.incident_id),
            "status": "ready",
            "backup_url": f"http://127.0.0.1:{service.backup_port}",
        }

    return app


if __name__ == "__main__":
    uvicorn.run(create_fake_worker(load_inventory(INVENTORY_PATH)), host="127.0.0.1", port=8101)
