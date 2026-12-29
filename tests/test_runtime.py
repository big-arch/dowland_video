"""Запуск, восстановление сети и защита от конфликта ботов без Telegram."""
import asyncio
from unittest.mock import AsyncMock

from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramConflictError
from aiogram.methods import GetMe, GetUpdates
import pytest

from mediagrab import __main__ as entry
from mediagrab.config import Settings
from mediagrab.runtime import instance_lock, hermes_has_receiver


def test_lock_is_released(tmp_path):
    with instance_lock(tmp_path) as first:
        assert first
        with instance_lock(tmp_path) as second:
            assert not second
    with instance_lock(tmp_path) as third:
        assert third


def test_hermes_preflight_checks_only_same_live_bot(tmp_path, monkeypatch):
    import os
    import json
    import hashlib
    monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path))
    key = hashlib.sha256(b"example-bot").hexdigest()[:16]
    path = tmp_path / f"telegram-bot-token-{key}.lock"
    path.write_text(json.dumps({"pid": os.getpid()}))
    assert hermes_has_receiver("example-bot")
    assert hermes_has_receiver("example-bot", expected_pid=os.getpid())
    assert not hermes_has_receiver("example-bot", expected_pid=os.getpid()+1)
    assert not hermes_has_receiver("another-bot")
    path.write_text("invalid")
    assert not hermes_has_receiver("example-bot")


async def test_startup_retries_on_network_error(tmp_path, monkeypatch):
    settings = Settings.from_env()
    settings.data_dir = tmp_path
    run = AsyncMock(side_effect=[OSError("network"), None])
    monkeypatch.setattr(entry, "run", run)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    await entry.run_with_recovery(settings)
    assert run.await_count == 2


async def test_conflicts_counted_only_on_updates(monkeypatch):
    poll = GetUpdates(timeout=20)
    error = TelegramConflictError(method=poll, message="conflict")
    sender = AsyncMock(side_effect=[error, True, error, []])
    monkeypatch.setattr(AiohttpSession, "make_request", sender)
    session = entry.PollSession()
    with pytest.raises(TelegramConflictError):
        await session.make_request(None, poll)
    await session.make_request(None, GetMe())
    assert session.conflicts == 1
    with pytest.raises(TelegramConflictError):
        await session.make_request(None, poll)
    assert session.conflicts == 2
    assert await session.make_request(None, poll) == []
    assert not session.conflicts and session.last_check is not None
    await session.close()
