"""Очередь задач, прогресс и отправка файлов в Telegram."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import secrets
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import FSInputFile, LinkPreviewOptions, Message

from .config import Settings
from .downloader import Downloader, MediaResult, Progress
from .errors import (
    BotError,
    BusyError,
    DownloadCancelled,
    DownloadFailed,
    FileTooLarge,
    RateLimited,
)
from .formatting import format_progress
from .keyboards import cancel_keyboard, quality_keyboard
from .storage import UserStore
from .texts import build_caption, error_text, status_text
from .utils import clamp_text, human_duration, human_size, safe_filename

log = logging.getLogger(__name__)

_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


@dataclass(slots=True)
class Job:
    id: str
    user_id: int
    chat_id: int
    url: str
    platform: str
    kind: str
    quality: int
    auto_fit: bool = False
    choice_token: str | None = None
    message_id: int | None = None
    acknowledged: asyncio.Event = field(default_factory=asyncio.Event)
    cancel: threading.Event = field(default_factory=threading.Event)
    created: float = field(default_factory=time.monotonic)
    uploading: bool = False
    uploaded: int = 0
    last_chunk: float = 0.0

    @property
    def cache_key(self) -> tuple:
        return (self.user_id, self.chat_id, hashlib.sha256(self.url.encode()).digest(),
                self.kind, self.quality, self.auto_fit)


class UploadFile(FSInputFile):
    """Считаем байты, принятые HTTP-клиентом, без загрузки файла в память."""

    def __init__(self, path: Path, filename: str, job: Job) -> None:
        super().__init__(path, filename=filename, chunk_size=256 * 1024)
        self.job = job

    async def read(self, bot: Bot):
        self.job.uploaded = 0
        self.job.last_chunk = time.monotonic()
        async for chunk in super().read(bot):
            yield chunk
            self.job.uploaded += len(chunk)
            self.job.last_chunk = time.monotonic()


@dataclass(slots=True)
class CachedFile:
    method: str
    file_id: str
    caption: str
    size: int
    expires: float


@dataclass(slots=True)
class Stats:
    started: float
    success: int = 0
    failed: int = 0
    cancelled: int = 0
    bytes_sent: int = 0
    reused: int = 0


class Runner:
    def __init__(
        self,
        bot: Bot,
        settings: Settings,
        store: UserStore,
        downloader: Downloader,
        *,
        interactive: bool = True,
    ) -> None:
        self.bot = bot
        self.settings = settings
        self.store = store
        self.downloader = downloader
        self.interactive = interactive
        self.stats = Stats(started=time.time())

        self._sem = asyncio.Semaphore(settings.max_concurrent)
        self._jobs: dict[str, Job] = {}
        self._cache: dict[tuple, CachedFile] = {}
        self._upload_timeout = 1800 if settings.local_api_url else 600
        self._upload_idle = max(45, settings.request_timeout * 3)
        self._confirm_timeout = self._upload_timeout if settings.local_api_url else max(90, self._upload_idle)
        self._last_started: dict[int, float] = {}
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ API

    @property
    def active_count(self) -> int:
        return len(self._jobs)

    async def enqueue(
        self,
        message: Message,
        *,
        url: str,
        platform: str,
        kind: str,
        quality: int,
        user_id: int | None = None,
        auto_fit: bool = False,
        choice_token: str | None = None,
        ignored: int = 0,
    ) -> Job:
        if user_id is None and message.from_user is not None:
            user_id = message.from_user.id
        if user_id is None:
            raise BotError("Не удалось определить пользователя.")

        now = time.monotonic()
        last = self._last_started.get(user_id)
        if last is not None and self.settings.rate_limit_sec > 0:
            elapsed = now - last
            if elapsed < self.settings.rate_limit_sec:
                raise RateLimited(math.ceil(self.settings.rate_limit_sec - elapsed))

        active = [j for j in self._jobs.values() if j.user_id == user_id]
        if any((j.url, j.kind, j.quality, j.auto_fit) == (url, kind, quality, auto_fit)
               and not j.cancel.is_set() for j in active):
            raise BusyError("Эта загрузка уже идёт. Для отмены отправьте /cancel.")
        if len(active) >= 4 or len(self._jobs) >= max(16, self.settings.max_concurrent * 4):
            raise BusyError("Очередь заполнена. Дождитесь окончания загрузки или отправьте /cancel.")

        job = Job(
            id=secrets.token_hex(4),
            user_id=user_id,
            chat_id=message.chat.id,
            url=url,
            platform=platform,
            kind=kind,
            quality=quality,
            auto_fit=auto_fit,
            choice_token=choice_token,
        )
        stage = "⬇️ Начинаю загрузку…"
        if auto_fit:
            stage = f"🔎 Ищу лучшее качество до {self.settings.max_upload_mb} МБ…"
        if len(self._jobs) >= self.settings.max_concurrent:
            stage = "⏳ В очереди. Начну автоматически, когда освободится место."
        if ignored:
            stage += f"\nБеру первую ссылку. Остальные пропущены ({ignored})."
        # Резервируем место до первого await, включая два одновременных сообщения.
        self._jobs[job.id] = job
        if self.settings.rate_limit_sec:
            self._last_started = {uid: t for uid, t in self._last_started.items()
                                  if now - t < self.settings.rate_limit_sec}
            self._last_started[user_id] = now
        # Извлечение метаданных и отправка первого статуса идут одновременно.
        task = asyncio.create_task(self._run(job), name=f"job-{job.id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        try:
            status = await asyncio.wait_for(message.answer(
                status_text(platform, kind, stage),
                reply_markup=cancel_keyboard(job.id) if self.interactive else None,
                link_preview_options=_NO_PREVIEW,
            ), timeout=8)
            job.message_id = status.message_id
        except BaseException:
            job.cancel.set()
            job.acknowledged.set()
            if self._last_started.get(user_id) == now:
                self._last_started.pop(user_id, None)
            await asyncio.gather(task, return_exceptions=True)
            raise
        job.acknowledged.set()
        return job

    def cancel(self, job_id: str, user_id: int | None = None) -> bool:
        job = self._jobs.get(job_id)
        if job is None or job.uploading:
            return False
        if user_id is not None and job.user_id != user_id:
            return False
        job.cancel.set()
        return True

    def cancel_user(self, user_id: int) -> int:
        cancelled = 0
        for job in self._jobs.values():
            if job.user_id == user_id and not job.cancel.is_set() and not job.uploading:
                job.cancel.set()
                cancelled += 1
        return cancelled

    def has_active(self, user_id: int) -> bool:
        return any(job.user_id == user_id for job in self._jobs.values())

    async def drain(self) -> None:
        await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def shutdown(self) -> None:
        for job in self._jobs.values():
            job.cancel.set()
        tasks = list(self._tasks)
        if tasks:
            # Сначала даём процессам время закрыть файлы, особенно на Windows.
            _, pending = await asyncio.wait(tasks, timeout=6)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    # --------------------------------------------------------------- worker

    async def _run(self, job: Job) -> None:
        workdir = self.settings.download_dir / job.id
        try:
            if job.cancel.is_set():
                raise DownloadCancelled()

            if await self._reuse(job):
                return

            # Ждём слот короткими интервалами, чтобы отмена в очереди срабатывала сразу.
            while True:
                if job.cancel.is_set():
                    raise DownloadCancelled()
                try:
                    await asyncio.wait_for(self._sem.acquire(), timeout=0.5)
                    break
                except asyncio.TimeoutError:
                    continue

            try:
                if job.cancel.is_set():
                    raise DownloadCancelled()
                started = time.monotonic()
                result = await self._download(job, workdir)
                downloaded = time.monotonic()
            finally:
                self._sem.release()

            await job.acknowledged.wait()
            if job.cancel.is_set():
                raise DownloadCancelled()

            job.uploading = True
            await self._upload(job, result)

            self.stats.success += 1
            self.stats.bytes_sent += result.size
            log.info(
                "job %s done: %s %s %s, queue=%.2fs download=%.2fs send=%.2fs",
                job.id,
                job.platform,
                job.kind,
                human_size(result.size),
                started - job.created, downloaded - started, time.monotonic() - downloaded,
            )
            await self._delete_status(job)

        except DownloadCancelled:
            self.stats.cancelled += 1
            log.info("job %s cancelled", job.id)
            await self._edit(job, "⏹ <b>Загрузка отменена</b>")

        except BotError as exc:
            self.stats.failed += 1
            log.warning("job %s failed: %s %s", job.id, job.platform, type(exc).__name__)
            markup = quality_keyboard(job.choice_token) if (
                self.interactive and isinstance(exc, FileTooLarge) and job.choice_token) else None
            await self._edit(job, error_text(exc), markup)

        except TelegramAPIError as exc:
            self.stats.failed += 1
            log.warning("job %s Telegram: %s", job.id, type(exc).__name__)
            await self._edit(job, "❌ Telegram не подтвердил отправку. Проверьте чат и повторите при необходимости.")
        except Exception as exc:
            self.stats.failed += 1
            log.error("job %s crashed: %s", job.id, type(exc).__name__)
            await self._edit(job, "❌ Внутренняя ошибка. Попробуйте ещё раз.")

        finally:
            if not self.settings.keep_files:
                await asyncio.to_thread(shutil.rmtree, workdir, True)
            self._jobs.pop(job.id, None)

    async def _download(self, job: Job, workdir: Path) -> MediaResult:
        queue: asyncio.Queue[Progress] = asyncio.Queue(maxsize=32)
        loop = asyncio.get_running_loop()

        def on_progress(progress: Progress) -> None:
            def push() -> None:
                if queue.full():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                queue.put_nowait(progress)

            try:
                loop.call_soon_threadsafe(push)
            except RuntimeError:  # цикл уже закрыт
                pass

        pump = asyncio.create_task(self._pump(job, queue))
        try:
            return await asyncio.to_thread(
                self.downloader.fetch,
                url=job.url,
                platform=job.platform,
                kind=job.kind,
                quality=job.quality,
                auto_fit=job.auto_fit,
                workdir=workdir,
                on_progress=on_progress,
                cancel=job.cancel,
            )
        finally:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)

    async def _pump(self, job: Job, queue: asyncio.Queue[Progress]) -> None:
        last_edit = 0.0
        while True:
            progress = await queue.get()
            now = time.monotonic()
            if now - last_edit < 2.0:
                continue
            last_edit = now
            await self._edit(
                job,
                format_progress(progress, job.kind, job.platform),
                cancel_keyboard(job.id) if self.interactive else None,
            )

    # -------------------------------------------------------------- sending

    async def _reuse(self, job: Job) -> bool:
        """Telegram хранит отправленный файл. Не передаём его заново в тот же чат."""
        now = time.monotonic()
        self._cache = {k: item for k, item in self._cache.items() if item.expires > now}
        if not self._cache:
            return False
        prefs = await self.store.get(job.user_id)
        key = job.cache_key + (prefs.send_as_document,)
        item = self._cache.get(key)
        if not item or job.cancel.is_set():
            return False
        await job.acknowledged.wait()
        if job.cancel.is_set():
            raise DownloadCancelled()
        job.uploading = True
        try:
            send = getattr(self.bot, f"send_{item.method}")
            await send(chat_id=job.chat_id, caption=item.caption, **{item.method: item.file_id})
        except TelegramBadRequest:
            self._cache.pop(key, None)
            job.uploading = False
            return False
        self.stats.success += 1
        self.stats.reused += 1
        self.stats.bytes_sent += item.size
        await self._delete_status(job)
        return True

    async def _upload(self, job: Job, result: MediaResult) -> None:
        job.last_chunk = time.monotonic()
        sending = asyncio.create_task(self._send(job, result))
        update = None
        previous = -1
        try:
            while True:
                if job.uploaded != previous and (update is None or update.done()):
                    if update is not None:
                        await asyncio.gather(update, return_exceptions=True)
                    previous = job.uploaded
                    if previous >= result.size:
                        text = status_text(job.platform, job.kind, "📤 Жду подтверждения Telegram…")
                    else:
                        text = format_progress(
                            Progress(stage="uploading", downloaded=previous, total=result.size),
                            job.kind, job.platform,
                        )
                    update = asyncio.create_task(self._edit(job, text))
                # Не блокируем передачу на редактировании статуса. После
                # последнего байта API может отдельно загружать файл в Telegram.
                done, _ = await asyncio.wait({sending}, timeout=min(4, self._upload_idle))
                if done:
                    return await sending
                elapsed = time.monotonic() - job.last_chunk
                if job.uploaded < result.size and elapsed >= self._upload_idle:
                    raise DownloadFailed(
                        "Передача файла в Telegram остановилась. Проверьте чат перед повторной попыткой."
                    )
                if job.uploaded >= result.size and elapsed >= self._confirm_timeout:
                    raise DownloadFailed(
                        "Telegram не подтвердил получение файла. Проверьте чат перед повторной попыткой."
                    )
        finally:
            tasks = [sending] if update is None else [sending, update]
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _send(self, job: Job, result: MediaResult) -> None:
        prefs = await self.store.get(job.user_id)
        caption = build_caption(
            title=result.title,
            uploader=result.uploader,
            duration=result.duration,
            platform=result.platform,
            size=result.size,
            source_url=result.source_url,
            kind=result.kind,
            width=result.width,
            height=result.height,
        )

        def remember(sent: Message, method: str) -> None:
            media = getattr(sent, method, None)
            if media and isinstance(media.file_id, str) and media.file_id:
                if len(self._cache) >= 128:
                    self._cache.pop(next(iter(self._cache)))
                key = job.cache_key + (prefs.send_as_document,)
                self._cache[key] = CachedFile(method, media.file_id, caption, result.size,
                                              time.monotonic() + 600)

        title = clamp_text(" ".join((result.title or "media").split()), 60)
        filename = safe_filename(title, max_length=60) + "." + result.ext
        document = UploadFile(result.path, filename, job)
        thumbnail = None
        if result.thumbnail and result.thumbnail.exists():
            thumbnail = FSInputFile(result.thumbnail, filename="thumb.jpg")

        if result.kind == "audio":
            try:
                sent = await self.bot.send_audio(
                    chat_id=job.chat_id,
                    audio=document,
                    title=title,
                    performer=clamp_text(result.uploader or "MediaGrab", 60),
                    duration=result.duration or None,
                    caption=caption,
                    thumbnail=thumbnail,
                    request_timeout=self._upload_timeout,
                )
                remember(sent, "audio")
            except TelegramBadRequest as exc:
                if "too big" in str(exc).lower():
                    raise DownloadFailed(
                        "Telegram не принял файл: превышен лимит размера. "
                        "Попробуйте качество ниже."
                    ) from exc
                remember(await self._send_document(job, document, caption, thumbnail), "document")
            return

        if (prefs.send_as_document or job.quality == 0 or job.quality >= 1440
                or result.ext not in {"mp4", "m4v", "mov"}):
            remember(await self._send_document(job, document, caption, thumbnail), "document")
            return

        try:
            sent = await self.bot.send_video(
                chat_id=job.chat_id,
                video=document,
                caption=caption,
                duration=result.duration or None,
                width=result.width or None,
                height=result.height or None,
                supports_streaming=True,
                thumbnail=thumbnail,
                request_timeout=self._upload_timeout,
            )
            remember(sent, "video")
        except TelegramBadRequest as exc:
            if "too big" in str(exc).lower():
                raise DownloadFailed(
                    "Telegram не принял файл: превышен лимит размера. "
                    "Попробуйте качество ниже."
                ) from exc
            remember(await self._send_document(job, document, caption, thumbnail), "document")

    async def _send_document(
        self,
        job: Job,
        document: FSInputFile,
        caption: str,
        thumbnail: FSInputFile | None,
    ) -> Message:
        try:
            return await self.bot.send_document(
                chat_id=job.chat_id,
                document=document,
                caption=caption,
                thumbnail=thumbnail,
                request_timeout=self._upload_timeout,
            )
        except TelegramBadRequest as exc:
            if "too big" in str(exc).lower():
                raise DownloadFailed(
                    "Telegram не принял файл: превышен лимит размера."
                ) from exc
            raise DownloadFailed("Telegram отклонил файл. Попробуйте другой формат.") from exc

    # --------------------------------------------------------------- helpers

    async def _edit(self, job: Job, text: str, markup=None) -> None:
        await job.acknowledged.wait()
        if not job.message_id:
            return
        try:
            await self.bot.edit_message_text(
                chat_id=job.chat_id,
                message_id=job.message_id,
                text=text,
                reply_markup=markup,
                request_timeout=6,
                link_preview_options=_NO_PREVIEW,
            )
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
            log.debug("edit status failed: %s", exc)
        except TelegramAPIError as exc:
            log.debug("edit status failed: %s", exc)

    async def _delete_status(self, job: Job) -> None:
        if not job.message_id:
            return
        try:
            await self.bot.delete_message(job.chat_id, job.message_id, request_timeout=5)
        except TelegramAPIError:
            pass

    def status_line(self) -> str:
        uptime = human_duration(time.time() - self.stats.started)
        return (
            f"<b>📊 Статистика</b>\n"
            f"Аптайм: {uptime}\n"
            f"Успешно: {self.stats.success}\n"
            f"Из кэша Telegram: {self.stats.reused}\n"
            f"Ошибок: {self.stats.failed}\n"
            f"Отменено: {self.stats.cancelled}\n"
            f"Отправлено: {human_size(self.stats.bytes_sent)}\n"
            f"Активных задач: {self.active_count}"
        )
