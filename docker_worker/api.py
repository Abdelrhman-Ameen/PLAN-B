import os
from ipaddress import IPv4Address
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
WORKER_PORT = 8101
BACKUP_HEARTBEAT_PORT = 9100


class Incident(BaseModel):
    incident_id: UUID
    service_id: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,47}$")]


def load_services(path, guest_ip="127.0.0.1"):
    inventory = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    address = IPv4Address(guest_ip)
    if address.is_unspecified or address.is_multicast:
        raise ValueError("Use a specific guest interface address.")
    services = {}
    for service_id, spec in inventory["services"].items():
        if service_id not in {"voice", "internet", "sms", "ussd"} or spec["runtime"] != "docker":
            continue
        service = Service(
            image=spec["image"],
            cpu=spec["cpu"],
            ram_mib=spec["ram_mib"],
            backup_port=spec["backup_port"],
            guest_ip=str(address),
            guest_port=spec.get("guest_port"),
        )
        if any(
            type(port) is not int or not 1 <= port <= 65535
            for port in (service.backup_port, service.published_port)
        ):
            raise ValueError(f"Invalid backup or guest port for {service_id}")
        if {service.backup_port, service.published_port} & {WORKER_PORT, BACKUP_HEARTBEAT_PORT}:
            raise ValueError(f"Backup or guest port is reserved for the worker or heartbeat: {service_id}")
        if any(type(limit) is not int or limit <= 0 for limit in (service.cpu, service.ram_mib)):
            raise ValueError(f"Invalid resource limits for {service_id}")
        services[service_id] = service

    host_ports = {service.backup_port for service in services.values()}
    guest_ports = {service.published_port for service in services.values()}
    if len(host_ports) != len(services) or len(guest_ports) != len(services):
        raise ValueError("Backup services must have distinct host and guest ports.")
    return services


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


GUEST_IP = os.environ.get("PLANB_GUEST_IP", "127.0.0.1")
app = create_app(
    load_services(os.environ.get("PLANB_INVENTORY", DEFAULT_INVENTORY), GUEST_IP),
    DockerRuntime(),
)


if __name__ == "__main__":
    uvicorn.run(app, host=GUEST_IP, port=WORKER_PORT)
