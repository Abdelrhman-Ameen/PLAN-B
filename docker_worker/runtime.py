import json
import os
import subprocess
import time
from dataclasses import dataclass
from http.client import HTTPException

import requests


MANAGED_LABEL = "planb.worker"
SERVICE_LABEL = "planb.service"
INCIDENT_LABEL = "planb.incident"


class DockerError(RuntimeError):
    pass


@dataclass(frozen=True)
class Service:
    image: str
    cpu: int
    ram_mib: int
    backup_port: int
    guest_ip: str = "127.0.0.1"
    guest_port: int | None = None

    @property
    def backup_url(self):
        return f"http://127.0.0.1:{self.backup_port}"

    @property
    def published_port(self):
        return self.backup_port if self.guest_port is None else self.guest_port

    @property
    def probe_url(self):
        return f"http://{self.guest_ip}:{self.published_port}"


def docker_cli(args, timeout):
    endpoint = "npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock"
    try:
        return subprocess.run(
            ["docker", "--host", endpoint, *args], capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise DockerError(f"Docker timed out during {' '.join(args[:2])}") from exc
    except OSError as exc:
        raise DockerError(f"Docker CLI unavailable: {exc}") from exc


def probe(url, timeout):
    response = requests.get(url, timeout=timeout, allow_redirects=False)
    return response.status_code, response.content


class DockerRuntime:
    def __init__(self, cli=docker_cli, request=probe, startup_timeout=30):
        self.cli = cli
        self.request = request
        self.startup_timeout = startup_timeout

    def command(self, *args, deadline=None, missing=()):
        timeout = 10 if deadline is None else min(10, deadline - time.monotonic())
        if timeout <= 0:
            raise DockerError("Docker startup deadline exceeded")
        result = self.cli(args, timeout)
        if result.returncode == 0:
            return result.stdout
        if any(message in result.stderr.lower() for message in missing):
            return None
        raise DockerError(result.stderr.strip() or f"Docker exited with code {result.returncode}")

    def inspect(self, name, deadline=None):
        output = self.command(
            "container", "inspect", name, deadline=deadline,
            missing=("no such container", "no such object"),
        )
        return json.loads(output)[0] if output is not None else None

    def assert_owned(self, container, service_id, incident_id):
        labels = container["Config"].get("Labels") or {}
        if labels.get(MANAGED_LABEL) != "docker" or labels.get(SERVICE_LABEL) != service_id:
            raise DockerError("Container name is occupied by an unmanaged container")
        if labels.get(INCIDENT_LABEL) != incident_id:
            raise DockerError("Container belongs to a different incident")

    def recover(self, service_id, incident_id, service):
        name = f"planb-{service_id}-backup"
        deadline = time.monotonic() + self.startup_timeout
        container = self.inspect(name, deadline)
        if container is not None:
            self.assert_owned(container, service_id, incident_id)
            if container["State"]["Running"]:
                binding = container["NetworkSettings"]["Ports"].get("8080/tcp") or []
                expected = {"HostIp": service.guest_ip, "HostPort": str(service.published_port)}
                limits = container["HostConfig"]
                if (
                    binding != [expected]
                    or container["Config"]["Image"] != service.image
                    or limits.get("NanoCpus") != service.cpu * 1_000_000_000
                    or limits.get("Memory") != service.ram_mib * 1024 * 1024
                ):
                    raise DockerError("Managed container does not match configuration")
                self.wait_until_ready(service, service_id, deadline)
                return
            self.command("container", "rm", container["Id"], deadline=deadline)

        cached = self.command(
            "image", "inspect", service.image, deadline=deadline,
            missing=("no such image", "no such object"),
        )
        if cached is None:
            raise DockerError(f"Local image {service.image} is missing")

        try:
            self.command(
                "run", "--detach", "--pull=never", "--name", name,
                "--label", f"{MANAGED_LABEL}=docker",
                "--label", f"{SERVICE_LABEL}={service_id}",
                "--label", f"{INCIDENT_LABEL}={incident_id}",
                "--cpus", str(service.cpu), "--memory", f"{service.ram_mib}m",
                "--publish", f"{service.guest_ip}:{service.published_port}:8080",
                "--env", f"SERVICE_ID={service_id}", "--env", "ROLE=backup", service.image,
                deadline=deadline,
            )
            self.wait_until_ready(service, service_id, deadline)
        except DockerError as exc:
            try:
                self.release(service_id, incident_id)
            except DockerError as cleanup_error:
                raise DockerError(f"{exc}; cleanup could not be confirmed: {cleanup_error}") from exc
            raise

    def wait_until_ready(self, service, service_id, deadline):
        expected = {"service_id": service_id, "role": "backup"}
        last_error = "health timeout"
        while time.monotonic() < deadline:
            try:
                timeout = max(0.001, min(1, deadline - time.monotonic()))
                health, _ = self.request(f"{service.probe_url}/health", timeout)
                remaining = deadline - time.monotonic()
                if health != 200:
                    last_error = f"health endpoint returned HTTP {health}"
                elif remaining > 0:
                    status, body = self.request(f"{service.probe_url}/", min(1, remaining))
                    if status != 200:
                        last_error = f"identity endpoint returned HTTP {status}"
                    else:
                        identity = json.loads(body)
                        if (
                            isinstance(identity, dict)
                            and all(identity.get(key) == value for key, value in expected.items())
                            and time.monotonic() <= deadline
                        ):
                            return
                        last_error = "backup identity did not match"
            except (HTTPException, OSError, ValueError) as exc:
                last_error = str(exc)
            time.sleep(max(0, min(0.15, deadline - time.monotonic())))
        raise DockerError(f"Backup did not become healthy: {last_error}")

    def release(self, service_id, incident_id):
        container = self.inspect(f"planb-{service_id}-backup")
        if container is None:
            return
        self.assert_owned(container, service_id, incident_id)
        self.command("container", "rm", "--force", container["Id"])
