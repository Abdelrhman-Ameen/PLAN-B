from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

from orchestrator.scheduler import Capacity, Incident, Scheduler, load_inventory


INVENTORY_PATH = Path(__file__).resolve().parents[2] / "services.yaml"


class Clock:
    now = 0

    def __call__(self):
        return self.now


@pytest.fixture
def config_file(tmp_path):
    def write(update):
        data = yaml.safe_load(INVENTORY_PATH.read_text(encoding="utf-8"))
        update(data)
        path = tmp_path / "services.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return path

    return write


def test_full_outage_admits_backups_as_capacity_increases():
    clock = Clock()
    scheduler = Scheduler(load_inventory(INVENTORY_PATH), clock)
    internet = Incident("i", "internet")
    voice = Incident("v", "voice")
    sms = Incident("s", "sms")
    ussd = Incident("u", "ussd")

    scheduler.enqueue(internet)
    clock.now = 2
    scheduler.enqueue(voice)
    scheduler.enqueue(ussd)
    clock.now = 4
    scheduler.enqueue(sms)
    assert scheduler.admit() == ()
    assert scheduler.snapshot().reserved == Capacity(0, 0)

    clock.now = 5
    assert scheduler.admit() == (voice,)
    assert scheduler.snapshot().queued == (internet, sms, ussd)
    assert scheduler.snapshot().available == Capacity(0, 512)
    assert scheduler.set_budget(Capacity(2, 2048)) == (internet,)
    assert scheduler.snapshot().reserved == Capacity(2, 1536)
    assert scheduler.set_budget(Capacity(4, 2048)) == (sms, ussd)
    assert scheduler.snapshot().available == Capacity(0, 0)
    assert scheduler.admit() == ()


def test_equal_priorities_keep_arrival_order(config_file):
    path = config_file(lambda data: data["services"]["internet"].update(priority=1))
    clock = Clock()
    scheduler = Scheduler(load_inventory(path), clock)
    internet = Incident("i", "internet")
    voice = Incident("v", "voice")
    scheduler.enqueue(internet)
    scheduler.enqueue(voice)
    clock.now = 5
    assert scheduler.admit() == (internet,)
    assert scheduler.snapshot().queued == (voice,)


def test_arrival_at_deadline_enters_next_batch():
    clock = Clock()
    scheduler = Scheduler(load_inventory(INVENTORY_PATH), clock)
    internet = Incident("i", "internet")
    voice = Incident("v", "voice")
    scheduler.enqueue(internet)
    clock.now = 5
    scheduler.enqueue(voice)
    assert scheduler.admit() == (internet,)
    assert scheduler.snapshot().collecting == (voice,)
    assert scheduler.set_budget(Capacity(2, 2048)) == ()
    clock.now = 10
    assert scheduler.admit() == (voice,)


@pytest.mark.parametrize("budget", [Capacity(0, 1024), Capacity(2, 512)])
def test_shortage_leaves_head_queued_without_partial_reservation(budget):
    clock = Clock()
    scheduler = Scheduler(load_inventory(INVENTORY_PATH), clock)
    internet = Incident("i", "internet")
    sms = Incident("s", "sms")
    scheduler.set_budget(budget)
    scheduler.enqueue(sms)
    scheduler.enqueue(internet)
    clock.now = 5
    assert scheduler.admit() == ()
    assert scheduler.snapshot().queued == (internet, sms)
    assert scheduler.snapshot().available == budget
    assert scheduler.set_budget(Capacity(2, 2048)) == (internet, sms)


def test_concurrent_admission_never_reserves_twice():
    clock = Clock()
    scheduler = Scheduler(load_inventory(INVENTORY_PATH), clock)
    voice = Incident("v", "voice")
    scheduler.enqueue(voice)
    clock.now = 5
    with ThreadPoolExecutor(max_workers=4) as pool:
        admissions = tuple(pool.map(lambda _: scheduler.admit(), range(8)))
    assert admissions.count((voice,)) == 1
    assert admissions.count(()) == 7
    assert scheduler.snapshot().reserved == Capacity(1, 512)


def test_rejected_budget_keeps_reservations_and_total():
    clock = Clock()
    scheduler = Scheduler(load_inventory(INVENTORY_PATH), clock)
    scheduler.enqueue(Incident("v", "voice"))
    clock.now = 5
    scheduler.admit()
    before = scheduler.snapshot()
    for budget, message in [
        (Capacity(0, 1024), "reservations"),
        (Capacity(1, 256), "reservations"),
        (Capacity(5, 2048), "workload_ceiling"),
        (Capacity(2, 2049), "workload_ceiling"),
        (Capacity(-1, 1024), "budget.cpu"),
    ]:
        with pytest.raises(ValueError, match=message):
            scheduler.set_budget(budget)
        assert scheduler.snapshot() == before


@pytest.mark.parametrize(("field", "value"), [
    ("cpu", True), ("ram_mib", -1), ("priority", 0), ("runtime", "qemu"),
    ("primary_port", 65536), ("backup_port", 9100), ("image", ""),
])
def test_bad_service_fields_name_the_problem(config_file, field, value):
    path = config_file(lambda data: data["services"]["voice"].update({field: value}))
    with pytest.raises(ValueError, match=rf"services\.voice\.{field}"):
        load_inventory(path)


def test_invalid_service_id(config_file):
    def rename(data):
        data["services"]["Invalid Voice"] = data["services"].pop("voice")

    with pytest.raises(ValueError, match="services.Invalid Voice"):
        load_inventory(config_file(rename))


def test_duplicate_service_key(tmp_path):
    text = INVENTORY_PATH.read_text(encoding="utf-8")
    voice_line = next(line for line in text.splitlines() if line.startswith("  voice:"))
    path = tmp_path / "services.yaml"
    path.write_text(text + voice_line + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate YAML key"):
        load_inventory(path)


def test_invalid_worker_endpoint(config_file):
    with pytest.raises(ValueError, match="worker_url"):
        load_inventory(config_file(lambda data: data.update(worker_url="http://192.0.2.4:8101")))


def test_unreachable_capacity_is_a_configuration_error(config_file):
    path = config_file(lambda data: data["services"]["voice"].update(cpu=5))
    with pytest.raises(ValueError, match=r"services\.voice.*workload_ceiling"):
        load_inventory(path)


def test_heartbeat_is_not_an_incident_target():
    scheduler = Scheduler(load_inventory(INVENTORY_PATH))
    with pytest.raises(ValueError, match="service_id"):
        scheduler.enqueue(Incident("h", "heartbeat"))
    assert scheduler.snapshot().collecting == ()
