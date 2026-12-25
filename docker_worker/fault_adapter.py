import os
from ipaddress import IPv4Address
from threading import Lock

import uvicorn
from fastapi import FastAPI, HTTPException, Response

from docker_worker.manage import COMPOSE, PRIMARIES
from docker_worker.runtime import DockerError, DockerRuntime


def stop_primary(runtime, service_id):
    ids = runtime.command(
        *COMPOSE, "--profile", "vm", "ps", "--all", "--quiet", service_id
    ).splitlines()
    if not ids:
        raise HTTPException(404, "Ramses primary not found")
    if len(ids) != 1:
        raise HTTPException(409, "Expected exactly one Ramses primary")

    container = runtime.inspect(ids[0])
    if container is None:
        raise HTTPException(404, "Ramses primary not found")
    config = container["Config"]
    labels = config.get("Labels") or {}
    env = config.get("Env") or []
    if (
        labels.get("com.docker.compose.project") != "ramses"
        or labels.get("com.docker.compose.service") != service_id
        or labels.get("com.docker.compose.oneoff", "").lower() != "false"
        or config["Image"] != "planb/demo:v1"
        or f"SERVICE_ID={service_id}" not in env
        or "ROLE=primary" not in env
    ):
        raise HTTPException(409, "Container is not the requested Ramses primary")

    if container["State"]["Running"]:
        runtime.command("container", "stop", "--time", "2", container["Id"])
        container = runtime.inspect(container["Id"])
    if container is None or container["State"]["Status"] != "exited":
        raise HTTPException(503, "Could not confirm that the primary stopped")


def create_app(runtime):
    app = FastAPI(title="Ramses lab fault adapter")
    locks = {name: Lock() for name in PRIMARIES}

    @app.post("/lab/stop/{service_id}", status_code=204)
    def stop(service_id: str):
        if service_id not in locks:
            raise HTTPException(404, "Unknown Ramses primary")
        with locks[service_id]:
            try:
                stop_primary(runtime, service_id)
            except DockerError as exc:
                raise HTTPException(503, "Docker could not stop or verify the primary") from exc
        return Response(status_code=204)

    return app


app = create_app(DockerRuntime())


if __name__ == "__main__":
    address = IPv4Address(os.environ.get("RAMSES_GUEST_IP", "127.0.0.1"))
    if address.is_unspecified or address.is_multicast:
        raise ValueError("Use a specific Ramses interface address.")
    uvicorn.run(app, host=str(address), port=8103)
