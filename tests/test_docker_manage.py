import pytest

from docker_worker import manage


@pytest.fixture
def menu(monkeypatch):
    commands = []
    monkeypatch.setattr(manage, "run_docker", lambda *args: commands.append(args))

    def answer(*values):
        responses = iter(values)
        monkeypatch.setattr("builtins.input", lambda prompt="": next(responses))

    return commands, answer


def test_write_dockerfile_requires_confirmation(menu, tmp_path):
    _, answer = menu
    path = tmp_path / "Custom.Dockerfile"
    answer(str(path), "FROM scratch", "END", "n")
    manage.write_dockerfile()
    assert not path.exists()
    answer(str(path), "FROM scratch", "END", "y")
    manage.write_dockerfile()
    assert path.read_text() == "FROM scratch\n"


def test_build_custom_file_passes_path_and_tag_as_arguments(menu, tmp_path):
    commands, answer = menu
    path = tmp_path / "Custom Dockerfile"
    path.write_text("FROM scratch\n")
    answer(str(path), "planb/custom", "test-1")
    manage.build_image()
    assert commands == [("build", "--file", str(path), "--tag", "planb/custom:test-1", str(tmp_path))]


def test_invalid_paths_and_tags_are_rejected(menu, tmp_path):
    commands, answer = menu
    path = tmp_path / "Dockerfile"
    answer(str(path))
    with pytest.raises(ValueError, match="Dockerfile does not exist"):
        manage.build_image()
    path.touch()
    answer(str(path), "planb/demo", "invalid tag")
    with pytest.raises(ValueError, match="Invalid image name or tag"):
        manage.build_image()
    assert commands == []


@pytest.mark.parametrize("choice", ["1", "2"])
def test_unresolved_home_keeps_menu_open(menu, monkeypatch, capsys, choice):
    commands, answer = menu

    def missing_home(path):
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(manage.Path, "expanduser", missing_home)
    answer(choice, "~unknown/Dockerfile", "3", "0")
    manage.main()
    assert "Cannot resolve Dockerfile path" in capsys.readouterr().out
    assert commands == [("image", "ls"), ("container", "ls")]


def test_stop_is_confirmed_and_only_scopes_to_ramses_primaries(menu, capsys):
    commands, answer = menu
    answer("unimind-backend-1")
    with pytest.raises(ValueError, match="Only Ramses primaries"):
        manage.primary_action("stop")
    answer("voice", "n")
    manage.primary_action("stop")
    assert "Stop cancelled." in capsys.readouterr().out
    assert commands == []
    answer("voice", "y")
    manage.primary_action("stop")
    answer("internet")
    manage.primary_action("restart")
    assert commands == [(*manage.COMPOSE, "stop", "voice"), (*manage.COMPOSE, "restart", "internet")]


def test_list_and_cleanup_keep_compose_scope(menu):
    commands, answer = menu
    manage.list_docker()
    answer("n")
    manage.clean_ramses()
    assert commands == [("image", "ls"), ("container", "ls")]
    answer("y")
    manage.clean_ramses()
    assert commands[-1] == (*manage.COMPOSE, "--profile", "local", "down")
