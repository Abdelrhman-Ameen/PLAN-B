"""Dispatch admitted incidents and track their in-memory recovery status."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

import httpx

from orchestrator.scheduler import Capacity, Incident, Inventory, Scheduler


WORKER_TIMEOUT = 60.0
POLL_INTERVAL = 0.05
Status = Literal["primary", "queued", "starting", "ready", "failed"]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class ServiceStatus:
    service_id: str
    incident_id: str | None = None
    status: Status = "primary"
    backup_url: str | None = None
    error: str | None = None
    queued_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class IncidentConflict(ValueError):
    pass


class WorkerFailure(ValueError):
    pass


class Dispatcher:
    """Own recovery state on a single event loop."""

    def __init__(
        self,
        inventory: Inventory,
        scheduler: Scheduler,
        client: httpx.AsyncClient,
        worker_timeout: float = WORKER_TIMEOUT,
    ):
        self.scheduler = scheduler
        self._client = client
        self._recover_url = inventory.worker_url + "/recover"
        self._worker_timeout = worker_timeout
        self._backup_urls = {
            service_id: f"http://127.0.0.1:{service.backup_port}"
            for service_id, service in inventory.services.items()
        }
        self._services = {name: ServiceStatus(name) for name in inventory.services}
        self._incidents: dict[str, str] = {}
        self._completed_resets: set[Incident] = set()
        self._jobs: set[asyncio.Task[None]] = set()

    def service_status(self, service_id: str) -> ServiceStatus:
        return self._services[service_id]

    def submit(self, incident: Incident) -> None:
        # There is no await in this transition. Other requests on this loop
        # cannot interleave between checking and recording the incident.
        state = self.service_status(incident.service_id)
        existing = self._incidents.get(incident.incident_id)
        if existing == incident.service_id:
            return
        if existing is not None:
            raise IncidentConflict("Incident ID is already associated with another service.")
        if state.incident_id is not None:
            raise IncidentConflict("Service already has an active incident.")

        self.scheduler.enqueue(incident)
        self._incidents[incident.incident_id] = incident.service_id
        state.incident_id = incident.incident_id
        state.status = "queued"
        state.queued_at = utcnow()

    async def run(self) -> None:
        try:
            while True:
                self._start(self.scheduler.admit())
                await asyncio.sleep(POLL_INTERVAL)
        finally:
            jobs = tuple(self._jobs)
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)

    def _start(self, admissions: tuple[Incident, ...]) -> None:
        for incident in admissions:
            state = self.service_status(incident.service_id)
            state.status = "starting"
            state.started_at = utcnow()
            job = asyncio.create_task(self._recover(incident, state))
            self._jobs.add(job)
            job.add_done_callback(self._jobs.discard)

    def set_budget(self, budget: Capacity) -> None:
        self._start(self.scheduler.set_budget(budget))

    def was_reset(self, incident: Incident) -> bool:
        return incident in self._completed_resets

    def finish_reset(self, incident: Incident) -> None:
        state = self.service_status(incident.service_id)
        if state.status == "queued":
            removed = self.scheduler.cancel(incident)
        else:
            removed = self.scheduler.release(incident)
        if not removed:
            raise RuntimeError("The reset incident is not pending or reserved.")
        self._completed_resets.add(incident)
        self._services[incident.service_id] = ServiceStatus(incident.service_id)
        self._start(self.scheduler.admit())

    async def _recover(self, incident: Incident, state: ServiceStatus) -> None:
        try:
            state.backup_url = await self._request_recovery(incident)
        except (TimeoutError, httpx.TimeoutException):
            state.error = "Worker recovery timed out."
        except httpx.HTTPError:
            state.error = "Could not contact the recovery worker."
        except WorkerFailure as exc:
            state.error = str(exc)
        finally:
            # The worker response alone cannot confirm cleanup on failure.
            # Reservations remain held until the reset flow verifies release.
            state.status = "ready" if state.backup_url is not None else "failed"
            state.finished_at = utcnow()

    async def _request_recovery(self, incident: Incident) -> str:
        async with asyncio.timeout(self._worker_timeout):
            response = await self._client.post(
                self._recover_url,
                json={"incident_id": incident.incident_id, "service_id": incident.service_id},
                follow_redirects=False,
            )
        if response.status_code != 200:
            raise WorkerFailure(f"Worker returned HTTP {response.status_code}.")

        try:
            result = response.json()
        except ValueError as exc:
            raise WorkerFailure("Worker response was not valid JSON.") from exc
        if not isinstance(result, dict) or result.get("incident_id") != incident.incident_id:
            raise WorkerFailure("Worker response did not match the incident.")
        if result.get("status") == "failed":
            raise WorkerFailure("Worker reported recovery failure.")
        expected_url = self._backup_urls[incident.service_id]
        if result.get("status") != "ready" or result.get("backup_url") != expected_url:
            raise WorkerFailure("Worker did not confirm readiness at the expected backup URL.")
        return expected_url
