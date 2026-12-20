import os
from pathlib import Path
from threading import Lock
from typing import Annotated
from uuid import UUID

import uvicorn
import yaml
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, StringConstraints

from docker_worker.runtime import DockerError, DockerRuntime, Service


DEFAULT_INVENTORY = Path(__file__).with_name("services.yaml")


class Incident(BaseModel):
    incident_id: UUID
    service_id: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,47}$")]


def load_services(path):
    inventory = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return {
        service_id: Service(
            spec["image"], spec["cpu"], spec["ram_mib"], spec["backup_port"]
        )
        for service_id, spec in inventory["services"].items()
        if spec["runtime"] == "docker"
    }


def create_app(services, runtime):
    app = FastAPI(title="PLAN B Docker worker")
    locks = {service_id: Lock() for service_id in services}

    @app.post("/recover")
    def recover(incident: Incident):
        service_id = incident.service_id
        if service_id not in services:
            raise HTTPException(404, "Service is not configured for Docker recovery")

        incident_id = str(incident.incident_id)
        service = services[service_id]
        with locks[service_id]:
            try:
                runtime.recover(service_id, incident_id, service)
            except DockerError as exc:
                return {"incident_id": incident_id, "status": "failed", "error": str(exc)}
        return {"incident_id": incident_id, "status": "ready", "backup_url": service.backup_url}

    @app.post("/release", status_code=204)
    def release(incident: Incident):
        service_id = incident.service_id
        if service_id not in services:
            raise HTTPException(404, "Service is not configured for Docker recovery")

        with locks[service_id]:
            try:
                runtime.release(service_id, str(incident.incident_id))
            except DockerError as exc:
                raise HTTPException(409, str(exc)) from exc
        return Response(status_code=204)

    return app


app = create_app(load_services(os.environ.get("PLANB_INVENTORY", DEFAULT_INVENTORY)), DockerRuntime())


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8101)
