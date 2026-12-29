"""Настоящий диспетчер aiogram, локальная имитация ответов Telegram."""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery, Chat, Message, MessageEntity, Update, User

from mediagrab.config import Settings
from mediagrab.handlers import PendingStore, build_router, message_urls
from mediagrab.storage import UserPrefs, UserStore

USER = User(id=41, first_name="Tester", is_bot=False)
BOT = User(id=55, first_name="Bot", username="test_bot", is_bot=True)
CHAT = Chat(id=41, type="private")
URL = "https://www.example.org/post/?token=a%2Bb&b=2"


def message(text=None, **kwargs):
    return Message(message_id=100, chat=CHAT, from_user=USER, date=datetime.now(timezone.utc),
                   text=text, **kwargs)


def test_utf16_and_hidden_caption_links():
    msg = message("🎬 " + URL, entities=[MessageEntity(type="url", offset=3, length=len(URL))])
    assert message_urls(msg) == [URL]
    assert message_urls(message(caption="Тут", caption_entities=[
        MessageEntity(type="text_link", offset=0, length=3, url=URL),
    ])) == [URL]


@pytest.fixture
def dispatcher(tmp_path):
    bot = Bot(token="55:dummy")
    bot.session.make_request = AsyncMock(return_value=True)
    runner = AsyncMock()
    pending = PendingStore()
    dp = Dispatcher()
    dp.include_router(build_router(settings=Settings.from_env(), runner=runner, pending=pending,
                                    store=UserStore(tmp_path / "users.json", UserPrefs())))
    return dp, bot, runner, pending


@pytest.mark.parametrize("text,kind,quality,fit", [
    (URL, "video", 0, True), ("/best " + URL, "video", 0, False),
    ("/audio " + URL, "audio", 192, False),
])
async def test_direct_request(dispatcher, text, kind, quality, fit):
    dp, bot, runner, pending = dispatcher
    await dp.feed_update(bot, Update(update_id=1, message=message(text)))
    kwargs = runner.enqueue.await_args.kwargs
    assert (kwargs["platform"], kwargs["url"]) == ("generic", URL)
    assert (kwargs["kind"], kwargs["quality"], kwargs["auto_fit"]) == (kind, quality, fit)
    assert pending.get(kwargs["choice_token"]).user_id == USER.id
    bot.session.make_request.assert_not_called()


async def test_choose_then_button_uses_human_owner(dispatcher):
    dp, bot, runner, pending = dispatcher
    await dp.feed_update(bot, Update(update_id=2, message=message("/choose " + URL)))
    runner.enqueue.assert_not_awaited()
    sent = bot.session.make_request.await_args.args[1]
    data = sent.reply_markup.inline_keyboard[0][0].callback_data
    callback = CallbackQuery(id="test", chat_instance="1", data=data, from_user=USER,
                             message=message("Меню").model_copy(update={"from_user": BOT}))
    other = callback.model_copy(update={"from_user": USER.model_copy(update={"id": 42})})
    await dp.feed_update(bot, Update(update_id=3, callback_query=other))
    runner.enqueue.assert_not_awaited()
    await dp.feed_update(bot, Update(update_id=4, callback_query=callback))
    assert runner.enqueue.await_args.kwargs["user_id"] == USER.id


async def test_private_address_never_queued(dispatcher):
    dp, bot, runner, pending = dispatcher
    await dp.feed_update(bot, Update(update_id=5, message=message("http://127.0.0.1/a.mp4")))
    runner.enqueue.assert_not_awaited()
