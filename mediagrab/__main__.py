"""Точка входа: python -m mediagrab [--check] [--env-file .env]."""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import shutil
import sys
import time
from importlib.metadata import PackageNotFoundError, version
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramConflictError, TelegramUnauthorizedError
from aiogram.methods import GetUpdates
from aiogram.types import BotCommand

from . import __version__
from .config import Settings, load_dotenv
from .downloader import Downloader
from .handlers import PendingStore, build_router
from .middleware import AccessMiddleware
from .runner import Runner
from .runtime import hermes_has_receiver, instance_lock
from .storage import UserPrefs, UserStore
from .worker import ProcessDownloader

log = logging.getLogger("mediagrab")


def setup_logging(level: str, log_file: Path | None = None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)] if sys.stdout else []
    if log_file is not None:
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            handlers.append(
                RotatingFileHandler(
                    log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
                )
            )
        except OSError:
            pass

    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        handlers=handlers,
        force=True,
    )
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


class PollSession(AiohttpSession):
    """Отмечаем подтверждённую связь с Telegram без записи сообщений."""

    last_check = None
    conflicts = 0

    async def make_request(self, bot, method, timeout=None):
        try:
            result = await super().make_request(bot, method, timeout=timeout)
        except TelegramConflictError:
            if isinstance(method, GetUpdates):
                self.conflicts += 1
            raise
        if isinstance(method, GetUpdates):
            self.conflicts = 0
        if isinstance(method, GetUpdates) and (
            self.last_check is None or time.monotonic() - self.last_check >= 300
        ):
            log.info("Telegram polling OK")
            self.last_check = time.monotonic()
        return result


def build_bot(settings: Settings) -> Bot:
    timeout = 20
    if settings.local_api_url:
        session = PollSession(
            api=TelegramAPIServer.from_base(settings.local_api_url),
            timeout=timeout,
        )
    else:
        session = PollSession(timeout=timeout)

    return Bot(
        token=settings.bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


async def run(settings: Settings) -> None:
    bot = build_bot(settings)
    async with bot.context():
        await serve(settings, bot)


async def serve(settings: Settings, bot: Bot) -> None:
    dispatcher = Dispatcher()

    store = UserStore(
        settings.data_dir / "users.json",
        UserPrefs(
            video_height=settings.default_video_height,
            audio_kbps=settings.default_audio_kbps,
        ),
    )
    downloader = ProcessDownloader(settings)
    runner = Runner(bot, settings, store, downloader)
    pending = PendingStore()

    dispatcher.include_router(
        build_router(settings=settings, store=store, runner=runner, pending=pending)
    )

    access = AccessMiddleware(settings.allowed_user_ids)
    dispatcher.message.outer_middleware(access)
    dispatcher.callback_query.outer_middleware(access)

    me = await bot.me()
    log.info("MediaGrab %s запущен как @%s", __version__, me.username)
    log.info(
        "ffmpeg=%s, js_runtime=%s, лимит=%s МБ, слотов=%s",
        downloader.ffmpeg or "нет",
        ",".join(downloader.js_runtime or {}) or "нет",
        settings.max_upload_mb,
        settings.max_concurrent,
    )

    async def commands():
        # При конфликте новый процесс не должен заменять меню работающего бота.
        while bot.session.last_check is None:
            await asyncio.sleep(0.5)
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Начать"),
                BotCommand(command="choose", description="Выбрать качество по ссылке"),
                BotCommand(command="best", description="Максимум без снижения качества"),
                BotCommand(command="audio", description="Получить MP3 по ссылке"),
                BotCommand(command="settings", description="Качество по умолчанию"),
                BotCommand(command="cancel", description="Отменить загрузку"),
                BotCommand(command="help", description="Помощь"),
            ]
        )

    hook = await bot.get_webhook_info()
    if hook.url:
        log.error("У бота уже есть webhook. Остановите предыдущий способ получения сообщений.")
        return
    if settings.drop_pending_updates:
        await bot.delete_webhook(drop_pending_updates=True)

    async def watch_stop():
        stop = settings.data_dir / "stop.request"
        while True:
            await asyncio.sleep(1)
            if bot.session.conflicts >= 2:
                log.error("Другая копия уже получает сообщения. Останавливаю локальный опрос.")
                await dispatcher.stop_polling()
                return
            if stop.exists():
                stop.unlink(missing_ok=True)
                await dispatcher.stop_polling()
                return

    background = [asyncio.create_task(commands()), asyncio.create_task(watch_stop())]
    try:
        await dispatcher.start_polling(
            bot,
            polling_timeout=20,
            allowed_updates=["message", "callback_query"],
            handle_signals=True,
            close_bot_session=False,
        )
    finally:
        log.info("Останавливаюсь…")
        for task in background:
            task.cancel()
        await asyncio.gather(*background, return_exceptions=True)
        await runner.shutdown()


async def run_with_recovery(settings: Settings) -> None:
    """Сеть может появиться после входа в Windows. Повторяем только сбойный запуск."""
    delay = 2
    stop = settings.data_dir / "stop.request"
    while not stop.exists():
        try:
            await run(settings)
            return
        except TelegramUnauthorizedError:
            raise
        except (TelegramAPIError, OSError, asyncio.TimeoutError) as exc:
            log.warning("Telegram offline (%s), retry in %s s", type(exc).__name__, delay)
            for _ in range(delay):
                if stop.exists():
                    return
                await asyncio.sleep(1)
            delay = min(30, 2 * delay)


def run_check(settings: Settings) -> int:
    import aiogram
    import yt_dlp

    downloader = Downloader(settings)

    def dependency_version(name: str) -> str:
        try:
            return version(name)
        except PackageNotFoundError:
            return "не установлен"
    token_looks_ok = bool(
        re.fullmatch(r"\d{6,12}:[A-Za-z0-9_-]{25,}", settings.bot_token or "")
    )

    def line(name: str, value: str, ok: bool | None = None) -> str:
        mark = "" if ok is None else ("  OK  " if ok else " FAIL ")
        return f"{name:<16}{value}{mark}"

    rows = [
        line("Python", sys.version.split()[0]),
        line("aiogram", aiogram.__version__),
        line("yt-dlp", yt_dlp.version.__version__),
        line("YouTube EJS", dependency_version("yt-dlp-ejs")),
        line("curl-cffi", dependency_version("curl-cffi")),
        line("ffmpeg", downloader.ffmpeg or "не найден", bool(downloader.ffmpeg)),
        line(
            "JS runtime",
            ",".join(downloader.js_runtime or {}) or "не найден",
            bool(downloader.js_runtime),
        ),
        line(
            "BOT_TOKEN",
            "задан" if settings.bot_token else "не задан",
            token_looks_ok,
        ),
        line("Лимит файла", f"{settings.max_upload_mb} МБ"),
        line("Telegram API", "локальный" if settings.local_api_url else "облачный (до 50 МБ)"),
        line("Прокси", "задан" if settings.proxy else "не задан"),
        line("Слотов", str(settings.max_concurrent)),
        line("Каталог данных", str(settings.data_dir.resolve())),
        line("Каталог cookies", str(settings.cookies_dir.resolve())),
    ]

    cookies = []
    for platform in ("youtube", "instagram", "tiktok", "threads", "x", "rutube", "vk"):
        path = settings.cookies_dir / f"{platform}.txt"
        cookies.append(f"{platform}:{'да' if path.is_file() else 'нет'}")
    rows.append(line("Cookies", ", ".join(cookies)))

    print(f"\nMediaGrab {__version__} — проверка окружения\n" + "─" * 62)
    for row in rows:
        print(row)
    print("─" * 62)

    if hermes_has_receiver(settings.bot_token):
        print("Telegram уже подключён к Hermes с этим токеном. Для отдельного запуска нужен свободный бот.")
        return 1
    if not token_looks_ok:
        print("BOT_TOKEN выглядит неправильно: ожидается формат 123456789:AA...")
        return 1
    if not downloader.ffmpeg:
        print("Без ffmpeg не будет MP3 и склейки видео. Установите ffmpeg.")
        return 1
    print("Всё готово: python -m mediagrab\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="mediagrab", description="Telegram-бот MediaGrab")
    parser.add_argument("--check", action="store_true", help="проверить окружение и выйти")
    parser.add_argument("--stop", action="store_true", help="остановить запущенного локально бота")
    parser.add_argument("--env-file", default=".env", help="путь к .env (по умолчанию .env)")
    args = parser.parse_args(argv)

    load_dotenv(Path(args.env_file))
    settings = Settings.from_env()
    settings.ensure_dirs()
    setup_logging(settings.log_level, settings.data_dir / "bot.log")

    if args.check:
        return run_check(settings)

    if args.stop:
        with instance_lock(settings.data_dir) as acquired:
            if acquired:
                print("MediaGrab уже остановлен.")
            else:
                (settings.data_dir / "stop.request").touch()
                print("MediaGrab завершает работу.")
        return 0

    if not settings.bot_token:
        log.error("BOT_TOKEN не задан. Скопируйте .env.example в .env и вставьте токен.")
        return 2

    if hermes_has_receiver(settings.bot_token):
        log.error("Telegram уже подключён к Hermes. Второй опрос не запущен.")
        return 1

    started = time.monotonic()
    try:
        with instance_lock(settings.data_dir) as acquired:
            if not acquired:
                log.info("MediaGrab уже запущен в этом каталоге.")
                return 0
            (settings.data_dir / "stop.request").unlink(missing_ok=True)
            asyncio.run(run_with_recovery(settings))
    except KeyboardInterrupt:
        log.info("Прервано пользователем")
    except Exception as exc:
        log.error("Запуск остановлен (%s)", type(exc).__name__)
        return 1
    finally:
        log.info("Работа завершена за %.1f с", time.monotonic() - started)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
