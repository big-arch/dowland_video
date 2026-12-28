from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from aiogram import Bot
import pytest

from integrations.hermes import mediagrab_links as hook
from mediagrab.bridge import handle
from mediagrab.storage import UserPrefs


def request(**updates):
    return {"platform": "telegram", "source": {"chat_type": "dm", "user_id": "17", "chat_id": "17"},
            "message_id": "22", "text": "https://media.example.org/movie.mp4", **updates}


def test_hook_only_for_private_standalone_links(monkeypatch):
    submit = Mock()
    monkeypatch.setattr(hook, "_submit", submit)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "55:fake")
    for change in [
        {"platform": "discord"}, {"text": "О чём https://example.org/?"}, {"text": "Привет"},
        {"source": {"chat_type": "group", "chat_id": "-42", "user_id": "17"}},
        {"source": {"chat_type": "dm", "chat_id": "18", "user_id": "17"}},
        {"source": {"chat_type": "dm", "chat_id": "17", "user_id": "17", "thread_id": "2"}},
    ]:
        assert hook.consume(**request(**change)) is None
    submit.assert_not_called()
    assert hook.consume(**request()) == {"action": "handled"}
    payload = submit.call_args.args[0]
    assert payload == {"bot_id": "55", "uid": "17", "message_id": "22",
                       "url": "https://media.example.org/movie.mp4", "mode": "видео"}


@pytest.mark.parametrize("mode,quality,fit", [("видео", 0, True), ("максимум", 0, False), ("mp3", 192, False)])
async def test_bridge_preserves_access_and_deduplicates(monkeypatch, mode, quality, fit):
    accepted = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "55:fake")
    monkeypatch.setattr(hook, "_submit", accepted.append)
    event = request(text=mode + " https://example.org/video?x=y")
    hook.consume(**event)
    bot = Bot(token="55:fake")
    bot.session.make_request = AsyncMock()
    runner = SimpleNamespace(settings=SimpleNamespace(bot_token="55:fake", allowed_user_ids={17}),
                             bot=bot, enqueue=AsyncMock(),
                             store=SimpleNamespace(get=AsyncMock(return_value=UserPrefs())))
    seen = {}
    req = accepted[0]
    with pytest.raises(ValueError):
        await handle({**req, "bot_id": "56"}, runner, seen)
    await handle({**req, "uid": "18"}, runner, seen)
    runner.enqueue.assert_not_awaited()
    await handle(req, runner, seen)
    await handle(req, runner, seen)
    assert runner.enqueue.await_count == 1
    assert runner.enqueue.await_args.args[0].chat.id == 17
    options = runner.enqueue.await_args.kwargs
    assert options["quality"] == quality and options["auto_fit"] == fit
    bot.session.make_request.assert_not_called()
