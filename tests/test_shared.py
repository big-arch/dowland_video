"""Совместный запуск проверяет готовность шлюза без второго получателя Telegram."""

from __future__ import annotations

import json
import os
import subprocess
from unittest.mock import Mock

import pytest

from mediagrab import shared
from mediagrab.config import load_dotenv, read_dotenv


def test_read_project_settings_without_exporting_to_hermes(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text('# settings\nBOT_TOKEN="first"\nBOT_TOKEN=second\n', encoding="utf-8-sig")
    monkeypatch.setenv("BOT_TOKEN", "shell")
    assert read_dotenv(path) == {"BOT_TOKEN": "first"}
    assert os.environ["BOT_TOKEN"] == "shell"
    load_dotenv(path)
    assert os.environ["BOT_TOKEN"] == "shell"
    assert read_dotenv(tmp_path / "absent") == {}


@pytest.fixture()
def profile(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    project = tmp_path / "проект с пробелами"
    project.mkdir()
    plugin = home / "plugins" / "mediagrab_links"
    plugin.mkdir(parents=True)
    (plugin / "project.txt").write_text(str(project), encoding="utf-8-sig")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "55:test")
    cli = Mock(side_effect=[
        [{"name": "mediagrab_links", "status": "enabled", "source": "user"}],
        {"state": "ready"},
    ])
    monkeypatch.setattr(shared, "_cli", cli)
    state = {"pid": 123, "gateway_state": "running",
             "platforms": {"telegram": {"state": "connected", "writer_pid": 123}}}
    (home / "gateway_state.json").write_text(json.dumps(state), encoding="utf-8")
    lease = Mock(return_value=True)
    monkeypatch.setattr(shared, "hermes_has_receiver", lease)
    return home, project, home / "bin" / "hermes.exe", cli, lease


def test_shared_launch_only_ensures_one_gateway(profile):
    home, project, exe, cli, lease = profile
    shared.ensure(home, project, exe, "55:test", wait=0)
    assert cli.call_count == 2
    cli.assert_called_with(exe, "gateway", "ensure", "--no-replace", "--timeout", "60")
    lease.assert_called_once_with("55:test", expected_pid=123)


def test_wrong_profile_or_token_cannot_start_gateway(profile):
    home, project, exe, cli, _ = profile
    with pytest.raises(RuntimeError, match="профиле"):
        shared.ensure(home, home, exe, "55:test")
    with pytest.raises(RuntimeError, match="один Telegram"):
        shared.ensure(home, project, exe, "56:test")
    cli.assert_not_called()


def test_disabled_hook_cannot_start_gateway(profile):
    home, project, exe, cli, _ = profile
    cli.side_effect = [[{"name": "mediagrab_links", "status": "disabled", "source": "user"}]]
    with pytest.raises(RuntimeError, match="не включён"):
        shared.ensure(home, project, exe, "55:test")
    assert cli.call_count == 1


@pytest.mark.parametrize("failure", ["lease", "stale", "offline", "invalid", "attention"])
def test_inactive_or_stale_gateway_is_not_reported_ready(profile, failure):
    home, project, exe, cli, lease = profile
    state = home / "gateway_state.json"
    data = json.loads(state.read_text("utf8"))
    tg = data["platforms"]["telegram"]
    if failure == "lease":
        lease.return_value = False
    elif failure == "stale":
        tg["writer_pid"] = 999
    elif failure == "offline":
        tg["state"] = "failed"
    elif failure == "attention":
        tg["needs_attention"] = True
    state.write_text("{" if failure == "invalid" else json.dumps(data), encoding="utf8")
    with pytest.raises(RuntimeError, match="не подтверждено"):
        shared.ensure(home, project, exe, "55:test", wait=0)
    assert cli.call_count == 2


def test_command_failure_is_bounded_and_does_not_echo_output(monkeypatch, tmp_path):
    run = Mock(side_effect=subprocess.CalledProcessError(1, "cmd", output=b"sensitive"))
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError) as error:
        shared._cli(tmp_path / "hermes.exe", "gateway", "ensure", "--no-replace")
    assert "sensitive" not in str(error.value)
    assert run.call_args.kwargs["timeout"] < 90
