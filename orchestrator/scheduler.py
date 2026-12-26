"""In-memory batch scheduling for backup containers."""

import re
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Callable

import yaml


@dataclass(frozen=True)
class Capacity:
    cpu: int
    ram_mib: int

    def fits_within(self, limit: "Capacity") -> bool:
        return self.cpu <= limit.cpu and self.ram_mib <= limit.ram_mib


@dataclass(frozen=True)
class Service:
    priority: int
    resources: Capacity
    primary_port: int
    backup_port: int
    image: str


@dataclass(frozen=True)
class Inventory:
    batch_seconds: int
    budget: Capacity
    workload_ceiling: Capacity
    heartbeat_ports: dict[str, int]
    worker_url: str
    primary_fault_url: str
    services: dict[str, Service]


class UniqueKeyLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise ValueError("YAML merge keys are unsupported in the inventory")
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise ValueError(f"Duplicate YAML key in mapping at line {node.start_mark.line + 1}")
        return mapping


def _mapping(value, field: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be a mapping")
    return value


def _integer(value, field: str, minimum: int = 1) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field} must be an integer >= {minimum}")
    return value


def _capacity(value, field: str, minimum: int = 1) -> Capacity:
    values = _mapping(value, field)
    return Capacity(
        _integer(values.get("cpu"), f"{field}.cpu", minimum),
        _integer(values.get("ram_mib"), f"{field}.ram_mib", minimum),
    )


def load_inventory(path: str | Path) -> Inventory:
    """Validate the shared YAML contract without starting any services."""
    try:
        data = _mapping(yaml.load(Path(path).read_text(encoding="utf-8"), Loader=UniqueKeyLoader), "inventory")
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid inventory YAML: {exc}") from exc

    budget = _capacity(data.get("budget"), "budget", minimum=0)
    ceiling = _capacity(data.get("workload_ceiling"), "workload_ceiling")
    if not budget.fits_within(ceiling):
        raise ValueError("budget must fit within workload_ceiling")

    used_ports = {8000: "Controller", 8001: "Monitor", 8080: "Gateway"}

    def register_port(value, field: str) -> int:
        port = _integer(value, field)
        if port > 65535:
            raise ValueError(f"{field} must be <= 65535")
        if port in used_ports:
            raise ValueError(f"{field} shares port {port} with {used_ports[port]}")
        used_ports[port] = field
        return port

    def endpoint(field: str) -> str:
        value = data.get(field)
        match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", value) if isinstance(value, str) else None
        if match is None:
            raise ValueError(f"{field} must be an HTTP loopback URL with a port")
        register_port(int(match[1]), field)
        return value

    worker_url = endpoint("worker_url")
    primary_fault_url = endpoint("primary_fault_url")
    heartbeats = _mapping(data.get("heartbeat_ports"), "heartbeat_ports")
    heartbeat_ports = {
        site: register_port(heartbeats.get(site), f"heartbeat_ports.{site}")
        for site in ("ramses", "backup")
    }

    service_specs = _mapping(data.get("services"), "services")
    if not service_specs:
        raise ValueError("services must contain at least one service")
    services = {}
    for service_id, values in service_specs.items():
        field = f"services.{service_id}"
        if not isinstance(service_id, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", service_id):
            raise ValueError(f"{field} has an invalid service ID")
        if service_id == "heartbeat":
            raise ValueError(f"{field} is reserved for monitoring")
        spec = _mapping(values, field)
        if spec.get("runtime") != "docker":
            raise ValueError(f"{field}.runtime must be docker")
        image = spec.get("image")
        if not isinstance(image, str) or not image or any(c.isspace() for c in image):
            raise ValueError(f"{field}.image must be a nonempty image reference")
        resources = _capacity(spec, field)
        if not resources.fits_within(ceiling):
            raise ValueError(f"{field}.cpu and ram_mib must fit within workload_ceiling")
        services[service_id] = Service(
            priority=_integer(spec.get("priority"), f"{field}.priority"),
            resources=resources,
            primary_port=register_port(spec.get("primary_port"), f"{field}.primary_port"),
            backup_port=register_port(spec.get("backup_port"), f"{field}.backup_port"),
            image=image,
        )

    return Inventory(
        batch_seconds=_integer(data.get("batch_seconds", 5), "batch_seconds"),
        budget=budget,
        workload_ceiling=ceiling,
        heartbeat_ports=heartbeat_ports,
        worker_url=worker_url,
        primary_fault_url=primary_fault_url,
        services=services,
    )


@dataclass(frozen=True)
class Incident:
    incident_id: str
    service_id: str


@dataclass(frozen=True)
class SchedulerState:
    budget: Capacity
    reserved: Capacity
    queued: tuple[Incident, ...]
    collecting: tuple[Incident, ...]

    @property
    def available(self) -> Capacity:
        return Capacity(self.budget.cpu - self.reserved.cpu, self.budget.ram_mib - self.reserved.ram_mib)


class Scheduler:
    """Collect incidents and return admissions for a caller to dispatch."""

    def __init__(self, inventory: Inventory, clock: Callable[[], float] = monotonic):
        self._services = dict(inventory.services)
        self._batch_seconds = inventory.batch_seconds
        self._budget = inventory.budget
        self._ceiling = inventory.workload_ceiling
        self._clock = clock
        self._lock = Lock()
        self._reserved = Capacity(0, 0)
        self._reservations: dict[Incident, Capacity] = {}
        self._deadline = None
        self._collecting: list[Incident] = []
        self._queued: list[Incident] = []

    def enqueue(self, incident: Incident) -> None:
        if incident.service_id not in self._services:
            raise ValueError(f"Unknown service_id: {incident.service_id}")
        with self._lock:
            if incident in self._reservations or incident in self._queued or incident in self._collecting:
                return
            now = self._clock()
            self._finish_batch(now)
            if self._deadline is None:
                self._deadline = now + self._batch_seconds
            self._collecting.append(incident)

    def _finish_batch(self, now: float) -> None:
        if self._deadline is not None and now >= self._deadline:
            self._queued.extend(self._collecting)
            # Stable sort preserves arrival order between incidents with equal priority.
            self._queued.sort(key=lambda incident: self._services[incident.service_id].priority)
            self._collecting.clear()
            self._deadline = None

    def _admit(self) -> tuple[Incident, ...]:
        self._finish_batch(self._clock())
        admitted = []
        while self._queued:
            incident = self._queued[0]
            demand = self._services[incident.service_id].resources
            total = Capacity(self._reserved.cpu + demand.cpu, self._reserved.ram_mib + demand.ram_mib)
            if not total.fits_within(self._budget):
                break
            self._reserved = total
            self._reservations[incident] = demand
            admitted.append(self._queued.pop(0))
        return tuple(admitted)

    def admit(self) -> tuple[Incident, ...]:
        """Return newly reserved incidents after the current batch has matured."""
        with self._lock:
            return self._admit()

    def set_budget(self, budget: Capacity) -> tuple[Incident, ...]:
        """Set the total workload budget and admit newly eligible work."""
        _integer(budget.cpu, "budget.cpu", minimum=0)
        _integer(budget.ram_mib, "budget.ram_mib", minimum=0)
        with self._lock:
            if not self._reserved.fits_within(budget):
                raise ValueError("budget cannot be lower than reservations")
            if not budget.fits_within(self._ceiling):
                raise ValueError("budget must fit within workload_ceiling")
            self._budget = budget
            return self._admit()

    def snapshot(self) -> SchedulerState:
        with self._lock:
            self._finish_batch(self._clock())
            return SchedulerState(self._budget, self._reserved, tuple(self._queued), tuple(self._collecting))

    def cancel(self, incident: Incident) -> bool:
        """Remove a pending incident without changing any reservations."""
        with self._lock:
            if incident in self._collecting:
                self._collecting.remove(incident)
                if not self._collecting:
                    self._deadline = None
                return True
            if incident in self._queued:
                self._queued.remove(incident)
                return True
            return False

    def release(self, incident: Incident) -> bool:
        """Remove a reservation after the caller has confirmed worker cleanup."""
        with self._lock:
            demand = self._reservations.pop(incident, None)
            if demand is None:
                return False
            self._reserved = Capacity(self._reserved.cpu - demand.cpu, self._reserved.ram_mib - demand.ram_mib)
            return True
