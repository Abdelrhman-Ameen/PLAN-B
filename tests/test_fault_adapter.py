from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from docker_worker.fault_adapter import create_app
from docker_worker.manage import COMPOSE
from docker_worker.runtime import DockerError, DockerRuntime


@pytest.fixture
def adapter():
    runtime = Mock(spec=DockerRuntime)
    runtime.command.return_value = "container-id"
    runtime.inspect.return_value = {
        "Id": "container-id",
        "Config": {
            "Image": "planb/demo:v1",
            "Labels": {
                "com.docker.compose.project": "ramses",
                "com.docker.compose.service": "voice",
                "com.docker.compose.oneoff": "False",
            },
            "Env": ["SERVICE_ID=voice", "ROLE=primary"],
        },
        "State": {"Running": True, "Status": "running"},
    }
    with TestClient(create_app(runtime)) as client:
        yield client, runtime


def test_stops_only_requested_primary_and_confirms_exit(adapter):
    client, runtime = adapter
    running = runtime.inspect.return_value
    stopped = {**running, "State": {"Running": False, "Status": "exited"}}
    runtime.inspect.side_effect = [running, stopped, stopped]
    for _ in range(2):
        response = client.post("/lab/stop/voice")
        assert response.status_code == 204
        assert not response.content
    assert runtime.command.call_count == 3
    runtime.command.assert_any_call(*COMPOSE, "--profile", "vm", "ps", "--all", "--quiet", "voice")
    runtime.command.assert_any_call("container", "stop", "--time", "2", "container-id")


@pytest.mark.parametrize("target", ["heartbeat", "other", "planb-voice-backup", "ramses-voice-1", "VOICE"])
def test_rejects_unlisted_targets_before_calling_docker(adapter, target):
    client, runtime = adapter
    assert client.post(f"/lab/stop/{target}").status_code == 404
    runtime.command.assert_not_called()


@pytest.mark.parametrize("ids, status", [("", 404), ("id-1\nid-2", 409)])
def test_refuses_missing_or_ambiguous_primaries(adapter, ids, status):
    client, runtime = adapter
    runtime.command.return_value = ids
    assert client.post("/lab/stop/voice").status_code == status
    runtime.inspect.assert_not_called()


@pytest.mark.parametrize("key, value", [
    ("com.docker.compose.project", "unrelated"),
    ("com.docker.compose.service", "sms"),
    ("com.docker.compose.oneoff", "True"),
])
def test_refuses_unrelated_container_labels(adapter, key, value):
    client, runtime = adapter
    runtime.inspect.return_value["Config"]["Labels"][key] = value
    assert client.post("/lab/stop/voice").status_code == 409
    assert runtime.command.call_count == 1


def test_refuses_backup_even_if_compose_labels_match(adapter):
    client, runtime = adapter
    runtime.inspect.return_value["Config"]["Env"] = ["SERVICE_ID=voice", "ROLE=backup"]
    assert client.post("/lab/stop/voice").status_code == 409
    assert runtime.command.call_count == 1


def test_docker_failure_or_unconfirmed_stop_returns_503(adapter):
    client, runtime = adapter
    assert client.post("/lab/stop/voice").status_code == 503
    runtime.command.side_effect = DockerError("Docker unavailable")
    assert client.post("/lab/stop/voice").status_code == 503
