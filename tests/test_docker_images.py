import subprocess

import pytest

from docker_worker import manage


@pytest.fixture
def answer(monkeypatch):
    def set_answers(*values):
        responses = iter(values)
        monkeypatch.setattr("builtins.input", lambda prompt="": next(responses))

    return set_answers


def test_local_search_shows_exact_tag_and_id_or_empty_message(monkeypatch, answer, capsys):
    def docker(*args, capture=False):
        assert capture and args[:3] == ("image", "ls", "--no-trunc")
        if args[-1] == "planb/demo:v1":
            return "planb/demo:v1\tsha256:cached"
        assert args[-1] == "planb/demo:missing"
        return ""

    monkeypatch.setattr(manage, "run_docker", docker)
    answer("planb/demo", "v1", "planb/demo", "missing")
    manage.search_local_images()
    manage.search_local_images()
    output = capsys.readouterr().out
    assert "planb/demo:v1\tsha256:cached" in output
    assert "No local image matches planb/demo:missing" in output


def test_hub_search_displays_results_and_empty_message(monkeypatch, answer, capsys):
    def docker(*args, capture=False, timeout=None):
        assert capture and timeout == 20
        assert args[:2] == ("search", "--format")
        return "busybox\t3600" if args[-1] == "busybox" else ""

    monkeypatch.setattr(manage, "run_docker", docker)
    answer("busybox", "no-results")
    manage.search_docker_hub()
    manage.search_docker_hub()
    output = capsys.readouterr().out
    assert "busybox\t3600" in output
    assert "No Docker Hub repositories match no-results" in output


def test_pull_requires_confirmed_explicit_tag_then_inspects_result(monkeypatch, answer, capsys):
    calls = []

    def docker(*args, capture=False, timeout=None):
        assert capture
        calls.append(args)
        if args[0] == "pull":
            assert timeout == 180
            return "Status: Downloaded newer image"
        return "sha256:pulled"

    monkeypatch.setattr(manage, "run_docker", docker)
    answer("busybox", "")
    with pytest.raises(ValueError, match="explicit tag"):
        manage.pull_image()
    answer("busybox", "1.37.0-musl", "n")
    manage.pull_image()
    assert calls == []
    answer("busybox", "1.37.0-musl", "y")
    manage.pull_image()
    assert calls == [
        ("pull", "busybox:1.37.0-musl"),
        ("image", "inspect", "--format", "{{.Id}}", "busybox:1.37.0-musl"),
    ]
    assert "Verified locally: busybox:1.37.0-musl\tsha256:pulled" in capsys.readouterr().out


@pytest.mark.parametrize(("failure", "message"), [
    ("manifest unknown", "was not found. Verify the repository and tag"),
    ("manifest for busybox:build503 not found: manifest unknown", "busybox:build503 was not found"),
    ("toomanyrequests: pull rate limit", "Docker Hub rate limit reached"),
    ("dial tcp: lookup registry-1.docker.io: no such host", "Could not reach the registry"),
    ("unexpected HTTP status code: 503", "Could not reach the registry"),
])
def test_failed_pull_keeps_local_search_available(monkeypatch, answer, capsys, failure, message):
    def docker(*args, capture=False, timeout=None):
        if args[0] == "pull":
            raise subprocess.CalledProcessError(1, args, stderr=failure)
        assert args[:2] == ("image", "ls")
        return "planb/demo:v1\tsha256:cached"

    monkeypatch.setattr(manage, "run_docker", docker)
    answer("busybox", "build503", "y", "planb/demo", "v1")
    manage.pull_image()
    manage.search_local_images()
    output = capsys.readouterr().out
    assert message in output
    assert "planb/demo:v1\tsha256:cached" in output
    assert "Verified locally:" not in output


def test_offline_hub_search_and_timeout_return_actionable_messages(monkeypatch, answer, capsys):
    def docker(*args, capture=False, timeout=None):
        if args[0] == "search":
            raise subprocess.CalledProcessError(1, args, stderr="network is unreachable")
        raise subprocess.TimeoutExpired(args, timeout)

    monkeypatch.setattr(manage, "run_docker", docker)
    answer("busybox", "busybox", "test-tag", "yes")
    manage.search_docker_hub()
    manage.pull_image()
    output = capsys.readouterr().out
    assert "Could not reach the registry" in output
    assert "registry request timed out" in output
