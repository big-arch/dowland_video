"""Обработка разрешённых личных ссылок из Hermes. Не вызывает getUpdates."""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from aiogram.types import Chat, Message, User

from .__main__ import build_bot, setup_logging
from .config import Settings, load_dotenv
from .errors import BotError
from .links import GENERIC, detect_platform, is_playlist_url, normalize_url
from .runner import Runner
from .storage import UserPrefs, UserStore
from .texts import error_text
from .worker import ProcessDownloader

log = logging.getLogger("mediagrab.bridge")


async def handle(request, runner, seen):
    settings = runner.settings
    if str(request.get("bot_id")) != settings.bot_token.partition(":")[0]:
        raise ValueError("Unexpected Telegram identity")
    uid = int(request["uid"])
    mid = int(request["message_id"])
    if uid <= 0 or mid <= 0 or (settings.allowed_user_ids and uid not in settings.allowed_user_ids):
        return
    if (uid, mid) in seen:
        return
    if len(seen) >= 512:
        seen.pop(next(iter(seen)))
    seen[uid, mid] = True
    msg = Message(
        chat=Chat(id=uid, type="private"), from_user=User(id=uid, first_name="Telegram", is_bot=False),
        message_id=mid, date=datetime.now(timezone.utc),
    ).as_(runner.bot)
    url = normalize_url(request.get("url", ""))
    if not url or is_playlist_url(url):
        await msg.answer("Нужна публичная ссылка на один ролик.")
        return
    prefs = await runner.store.get(uid)
    mode = request["mode"]
    audio = mode == "mp3"
    try:
        await runner.enqueue(
            msg, url=url, platform=detect_platform(url) or GENERIC, kind="audio" if audio else "video",
            quality=prefs.audio_kbps if audio else (0 if mode == "максимум" else prefs.video_height),
            auto_fit=mode == "видео" and prefs.video_height == 0,
        )
    except BotError as exc:
        await msg.answer(error_text(exc))


async def run(settings):
    store = UserStore(settings.data_dir / "users.json", UserPrefs(
        video_height=settings.default_video_height, audio_kbps=settings.default_audio_kbps))
    seen = {}
    async with build_bot(settings).context() as bot:
        runner = Runner(bot, settings, store, ProcessDownloader(settings), interactive=False)
        try:
            while line := await asyncio.to_thread(sys.stdin.buffer.readline):
                try:
                    await handle(json.loads(line), runner, seen)
                except Exception as exc:
                    log.warning("Hermes input failed: %s", type(exc).__name__)
            # Hermes может обновляться, пока файл ещё передаётся.
            await runner.drain()
        finally:
            await runner.shutdown()


if __name__ == "__main__":
    load_dotenv(Path(".env"))
    settings = Settings.from_env()
    settings.ensure_dirs()
    setup_logging(settings.log_level, settings.data_dir / "bridge.log")
    if not settings.bot_token:
        raise SystemExit(2)
    asyncio.run(run(settings))
