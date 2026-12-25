"""Budget and verified failback controls."""

import asyncio
from dataclasses import asdict

import httpx

from orchestrator.dispatcher import Dispatcher, IncidentConflict, ServiceStatus
from orchestrator.scheduler import Capacity, Incident, Inventory


class ResetUnavailable(RuntimeError):
    pass


class Controls:
    def __init__(
        self, inventory: Inventory, dispatcher: Dispatcher, client: httpx.AsyncClient,
        *, worker_timeout: float,
    ):
        self._inventory = inventory
        self._dispatcher = dispatcher
        self._client = client
        self._release_url = inventory.worker_url + "/release"
        self._worker_timeout = worker_timeout
        self._resetting: set[str] = set()

    def budget(self) -> dict:
        state = self._dispatcher.scheduler.snapshot()
        queue = []
        for incidents, reason in (
            (state.queued, "waiting_for_capacity"),
            (state.collecting, "collecting_batch"),
        ):
            for incident in incidents:
                spec = self._inventory.services[incident.service_id]
                queue.append({
                    **asdict(incident), "runtime": "docker", "priority": spec.priority,
                    "status": "queued", "reason": reason,
                })
        return {
            "total": asdict(state.budget),
            "reserved": asdict(state.reserved),
            "available": asdict(state.available),
            "queue": queue,
        }

    def set_budget(self, budget: Capacity) -> dict:
        self._dispatcher.set_budget(budget)
        return self.budget()

    async def reset(self, incident: Incident) -> None:
        state = self._dispatcher.service_status(incident.service_id)
        if self._dispatcher.was_reset(incident):
            return
        if state.incident_id != incident.incident_id:
            raise IncidentConflict("Reset incident does not match the active incident.")
        if state.status == "starting" or incident.service_id in self._resetting:
            raise IncidentConflict("Recovery startup or another reset is in progress.")

        self._resetting.add(incident.service_id)
        initial_status = state.status
        try:
            await self._verify_primary(incident)
            # A newly admitted incident needs a fresh route check before release.
            if state.status != initial_status:
                raise IncidentConflict("Recovery state changed during verification. Retry reset.")
            if state.status != "queued":
                await self._release_backup(incident, state)
            self._dispatcher.finish_reset(incident)
        finally:
            self._resetting.remove(incident.service_id)

    async def _verify_primary(self, incident: Incident) -> None:
        port = self._inventory.services[incident.service_id].primary_port
        primary = f"http://127.0.0.1:{port}"
        try:
            async with asyncio.timeout(5):
                health = await self._client.get(primary + "/health", follow_redirects=False)
                if health.status_code != 200:
                    raise ResetUnavailable("Primary health check did not return HTTP 200.")
                identity = await self._get_json(primary + "/")
                if identity.get("service_id") != incident.service_id or identity.get("role") != "primary":
                    raise ResetUnavailable("Primary identity did not match the service.")
                route = await self._get_json(f"http://127.0.0.1:8080/routes/{incident.service_id}")
                if (
                    route.get("incident_id") != incident.incident_id
                    or route.get("service_id") != incident.service_id
                    or route.get("role") != "primary"
                    or route.get("verified") is not True
                ):
                    raise IncidentConflict("Gateway has not verified the matching primary route.")
        except IncidentConflict:
            raise
        except (TimeoutError, httpx.HTTPError, ValueError) as exc:
            raise ResetUnavailable("Could not verify the gateway route or primary.") from exc

    async def _get_json(self, url: str) -> dict:
        response = await self._client.get(url, follow_redirects=False)
        if response.status_code != 200:
            raise ResetUnavailable("Gateway or primary check did not return HTTP 200.")
        result = response.json()
        if not isinstance(result, dict):
            raise ResetUnavailable("Gateway or primary returned an invalid response.")
        return result

    async def _release_backup(self, incident: Incident, state: ServiceStatus) -> None:
        try:
            async with asyncio.timeout(self._worker_timeout):
                response = await self._client.post(
                    self._release_url, json=asdict(incident), follow_redirects=False,
                )
        except (TimeoutError, httpx.HTTPError) as exc:
            state.error = "Worker release could not be confirmed."
            raise ResetUnavailable(state.error) from exc
        if response.status_code != 204:
            state.error = f"Worker release returned HTTP {response.status_code}."
            raise ResetUnavailable(state.error)
