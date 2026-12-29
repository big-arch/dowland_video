"""Скачивание через yt-dlp: форматы, прогресс, отмена, лимиты размера."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import yt_dlp
from yt_dlp.networking import HEADRequest
from yt_dlp.networking.exceptions import RequestError

from . import threads as threads_module
from .config import Settings
from .links import GENERIC
from .quality import BEST_VIDEO, fit_selector
from .errors import (
    DownloadCancelled,
    DownloadFailed,
    FileTooLarge,
)
from .utils import human_size

log = logging.getLogger(__name__)

VIDEO_HEIGHTS = (2160, 1440, 1080, 720, 480, 360, 240, 144)
AUDIO_BITRATES = (320, 256, 192, 128, 96, 64)

ProgressCallback = Callable[["Progress"], None]

_VIDEO_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov", ".m4v"}


class MediaDL(yt_dlp.YoutubeDL):
    """Используем HTTP-клиенты Python, для которых процесс проверяет адрес сокета."""

    def build_request_director(self, handlers, preferences=None):
        allowed = [h for h in handlers if h.RH_KEY in {"Urllib", "Requests"}]
        return super().build_request_director(allowed, preferences)

    def urlopen(self, req):
        url = req if isinstance(req, str) else getattr(req, "url", None) or req.get_full_url()
        if not url.lower().startswith(("http://", "https://")):
            raise DownloadFailed("Нужна веб-ссылка на видео.")
        return super().urlopen(req)

    def process_info(self, info_dict):
        if info_dict.get("is_live") or info_dict.get("live_status") == "is_live":
            raise DownloadFailed("Прямой эфир ещё идёт. Пришлите запись после завершения.")
        for fmt in info_dict.get("requested_formats") or [info_dict]:
            if fmt.get("protocol") not in {
                "http", "https", "http_dash_segments", "http_dash_segments_generator",
                "m3u8", "m3u8_native", "ism",
            }:
                raise DownloadFailed("Для этого видео нет доступного веб-потока.")
        return super().process_info(info_dict)

    def choose_for_telegram(self, platform: str, limit: int) -> None:
        # Размер прямого файла у VK или у нескольких кнопок «Скачать»
        # часто известен только CDN. Не опрашиваем одиночные ссылки.
        attempts = 0

        def direct_size(fmt):
            nonlocal attempts
            if platform != "vk" and not fmt.get("mediagrab_variants"):
                return None
            if (attempts >= 3 or fmt.get("protocol") not in {"https", "http"}
                    or fmt.get("acodec") == "none" or not fmt.get("url")):
                return None
            attempts += 1
            try:
                request = HEADRequest(fmt["url"], headers=fmt.get("http_headers"),
                                      extensions={"timeout": 2})
                with self.urlopen(request) as response:
                    return int(response.headers.get("Content-Length") or 0)
            except (RequestError, ValueError, OSError):
                return None

        self.params["compat_opts"].add("manifest-filesize-approx")
        self.format_selector = fit_selector(self.format_selector, limit, direct_size)


@dataclass(slots=True)
class Progress:
    stage: str
    downloaded: int = 0
    total: int = 0
    speed: float = 0.0
    eta: int | None = None
    title: str = ""


@dataclass(slots=True)
class MediaResult:
    path: Path
    kind: str
    platform: str
    title: str
    source_url: str
    size: int
    uploader: str = ""
    duration: int | None = None
    width: int | None = None
    height: int | None = None
    thumbnail: Path | None = None

    @property
    def ext(self) -> str:
        return self.path.suffix.lower().lstrip(".")


def _find_cause(exc: BaseException, types: tuple[type, ...]) -> BaseException | None:
    current: BaseException | None = exc
    for _ in range(12):
        if current is None:
            return None
        if isinstance(current, types):
            return current
        current = current.__cause__ or current.__context__
    return None


def _friendly_error(text: str, platform: str) -> str:
    lowered = text.lower()

    if "dl_cancelled" in lowered:
        return "Загрузка отменена."
    if match := re.search(r"dl_too_large:(\d+):(\d+)", text):
        return FileTooLarge(int(match.group(1)), int(match.group(2))).user_message

    rules: list[tuple[str, str]] = [
        (
            r"sign in to confirm|confirm you.?re not a bot|not a bot",
            "YouTube запросил подтверждение. Проверьте доступ к ролику и актуальность cookies.",
        ),
        (
            r"login required|login_required|checkpoint|rate.?limit|"
            r"empty media response|requested content is not available|"
            r"please wait a few minutes|too many requests",
            "Сайт требует входа или временно ограничил запросы. Попробуйте позже "
            "или проверьте cookies для этой площадки.",
        ),
        (
            r"drm protected|drm-protected|digital rights management|protected by drm",
            "Видео защищено DRM. Загрузка недоступна.",
        ),
        (
            r"blocked private dns|blocked local|private address|blocked network",
            "Принимаю только ссылки на публичные сайты.",
        ),
        (
            r"private|is not available|not available in your country|geo.?restrict|"
            r"blocked in your country",
            "Контент приватный, удалён или недоступен в регионе сервера.",
        ),
        (
            r"age.?restrict|inappropriate for some users|adult",
            "У контента возрастное ограничение. Нужны cookies от аккаунта 18+.",
        ),
        (
            r"unsupported url",
            "Ссылка не распознана как медиа. Пришлите прямую ссылку на видео или пост.",
        ),
        (
            r"video unavailable|this video is unavailable|has been removed|"
            r"does not exist|404",
            "Видео недоступно: удалено, скрыто или ссылка неверная.",
        ),
        (
            r"no video formats|requested format is not available|only images",
            "Не удалось подобрать формат. Возможно, в посте только фото.",
        ),
        (
            r"timed out|timeout|connection|temporary failure|network",
            "Сеть или площадка не ответили. Попробуйте ещё раз через минуту.",
        ),
        (
            r"ffmpeg|postprocessing",
            "Ошибка обработки файла. Проверьте, что ffmpeg установлен и доступен.",
        ),
        (
            r"live event|is live|live stream",
            "Прямые трансляции не скачиваю — дождитесь окончания эфира.",
        ),
    ]
    for pattern, message in rules:
        if re.search(pattern, lowered):
            return message
    if platform == "tiktok":
        return (
            "TikTok не отдал видео. Откройте ссылку в браузере и проверьте доступность. "
            "Администратору: обновите yt-dlp с curl-cffi, добавьте TIKTOK_COOKIES_B64 "
            "или cookies/tiktok.txt; при блокировке IP настройте PROXY_URL."
        )
    if platform == "rutube":
        return (
            "Rutube не отдал видео. Проверьте доступность ролика из региона сервера "
            "и сохраните параметр ?p= в ссылке с доступом по ссылке. "
            "Администратору: при блокировке IP настройте PROXY_URL; "
            "для роликов с входом добавьте cookies/rutube.txt."
        )
    return "Не удалось скачать медиа. Ссылка может быть недоступна или площадка изменила правила."


class Downloader:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.ffmpeg = self._locate_ffmpeg(settings.ffmpeg_path)
        self.js_runtime = self._detect_js_runtime()
        self._threads = threads_module.ThreadsResolver(settings)

    # ------------------------------------------------------------- окружение

    @staticmethod
    def _locate_ffmpeg(configured: str | None) -> str | None:
        if configured:
            path = Path(configured).expanduser()
            if path.is_file():
                return str(path)
            if path.is_dir():
                for name in ("ffmpeg.exe", "ffmpeg"):
                    candidate = path / name
                    if candidate.exists():
                        return str(candidate)
            if found := shutil.which(configured):
                return found
        return shutil.which("ffmpeg")

    def _detect_js_runtime(self) -> dict[str, dict] | None:
        preferred = (self.settings.js_runtime or "auto").lower()
        if preferred not in {"auto", "", "none"}:
            return {preferred: {}}
        if preferred == "none":
            return {}
        for runtime in ("node", "deno", "bun"):
            if shutil.which(runtime):
                return {runtime: {}}
        log.warning(
            "Не найден JS runtime (node/deno): YouTube может отдавать не все форматы."
        )
        return None

    def _cookiefile(self, platform: str) -> str | None:
        if platform == GENERIC:
            return None
        for name in (f"{platform}.txt", "cookies.txt"):
            path = self.settings.cookies_dir / name
            if path.is_file() and path.stat().st_size > 0:
                return str(path)
        return None

    # ------------------------------------------------------------------ API

    def fetch(
        self,
        *,
        url: str,
        platform: str,
        kind: str,
        quality: int,
        workdir: Path,
        on_progress: ProgressCallback,
        cancel: threading.Event,
        auto_fit: bool = False,
    ) -> MediaResult:
        """Скачивает видео в выбранном качестве; MP3 подгоняет под лимит."""
        workdir = workdir.resolve()
        workdir.mkdir(parents=True, exist_ok=True)

        if kind == "audio" and not self.ffmpeg:
            raise DownloadFailed(
                "Для MP3 нужен ffmpeg. Установите его и перезапустите бота (см. README)."
            )

        if kind == "video" and quality == BEST_VIDEO and not self.ffmpeg:
            raise DownloadFailed(
                "Для лучшего качества нужен ffmpeg: видео и звук могут быть раздельными. "
                "Установите ffmpeg или выберите конкретное разрешение."
            )

        if platform == "threads" and self.settings.threads_enabled:
            try:
                return self._fetch_threads(
                    url=url,
                    kind=kind,
                    quality=quality,
                    workdir=workdir / "threads",
                    auto_fit=auto_fit,
                    on_progress=on_progress,
                    cancel=cancel,
                )
            except DownloadCancelled:
                raise
            except DownloadFailed as exc:
                log.warning("Threads resolver: %s", type(exc).__name__)
                if not self._looks_like_network_error(exc):
                    raise
                # падаем в общий yt-dlp-путь ниже

        # При неизвестном размере допускаем лишь одну повторную попытку.
        # Для ручного выбора никогда не снижаем установленное качество.
        ladder = [quality]
        if auto_fit and kind == "video" and quality == BEST_VIDEO:
            ladder.append(720)
        last_error: DownloadFailed | None = None

        for index, value in enumerate(ladder):
            if cancel.is_set():
                raise DownloadCancelled()
            attempt_dir = workdir / f"try{index}"
            try:
                return self._fetch_ytdlp(
                    url=url,
                    platform=platform,
                    kind=kind,
                    value=value,
                    workdir=attempt_dir,
                    on_progress=on_progress,
                    cancel=cancel,
                    force_generic=(platform == "threads"),
                    auto_fit=auto_fit,
                )
            except FileTooLarge as exc:
                if index + 1 >= len(ladder) or not exc.retry_lower:
                    raise
                last_error = exc
                log.info("Файл больше лимита (%s), пробую ниже", human_size(exc.size))
                shutil.rmtree(attempt_dir, ignore_errors=True)
                continue

        raise last_error or DownloadFailed("Не удалось скачать медиа.")

    @staticmethod
    def _looks_like_network_error(exc: DownloadFailed) -> bool:
        text = (exc.technical or "").lower()
        return "threads http" in text or "threads network" in text or "cdn" in text

    @staticmethod
    def _ladder(kind: str, quality: int) -> list[int]:
        values = VIDEO_HEIGHTS if kind == "video" else AUDIO_BITRATES
        index = next((i for i, value in enumerate(values) if value <= quality), len(values) - 1)
        return list(values[index:])

    # ------------------------------------------------------------- yt-dlp

    def _video_format(self, height: int) -> str:
        # Сначала качество, без предпочтения H.264/MP4 перед более высоким
        # разрешением в другом кодеке. Ноль означает исходный максимум.
        bound = "" if height == BEST_VIDEO else f"[height<=?{height}]"
        if self.ffmpeg:
            return f"bv*{bound}+ba/b{bound}"
        return f"b{bound}"

    def _base_options(
        self,
        *,
        platform: str,
        kind: str,
        value: int,
        workdir: Path,
        on_progress: ProgressCallback,
        cancel: threading.Event,
    ) -> dict:
        max_bytes = self.settings.max_upload_bytes
        # Для MP3 исходный поток может быть больше лимита: после перекодирования
        # файл станет меньше. Ограничиваем только совсем большие исходники.
        source_limit = (
            max_bytes
            if kind == "video"
            else max(max_bytes * 8, 768 * 1024 * 1024)
        )
        workdir = workdir.resolve()
        workdir.mkdir(parents=True, exist_ok=True)

        def hook(status: dict) -> None:
            if cancel.is_set():
                raise DownloadCancelled()
            info = status.get("info_dict") or {}
            if status.get("status") == "downloading":
                total = int(status.get("total_bytes") or status.get("total_bytes_estimate") or 0)
                downloaded = int(status.get("downloaded_bytes") or 0)
                # total_bytes_estimate бывает завышен для HLS. Жёсткая граница
                # опирается только на подтверждённый размер или полученные байты.
                actual = max(downloaded, int(status.get("total_bytes") or 0))
                if actual > source_limit:
                    raise FileTooLarge(actual, max_bytes, retry_lower=(info.get("height") or 0) > 720)
                on_progress(
                    Progress(
                        stage="downloading",
                        downloaded=downloaded,
                        total=total,
                        speed=float(status.get("speed") or 0),
                        eta=status.get("eta"),
                        title=str(info.get("title") or ""),
                    )
                )
            elif status.get("status") == "finished":
                on_progress(
                    Progress(
                        stage="processing",
                        downloaded=int(status.get("downloaded_bytes") or 0),
                        total=int(status.get("total_bytes") or 0),
                        title=str(info.get("title") or ""),
                    )
                )

        def pp_hook(status: dict) -> None:
            if cancel.is_set():
                raise DownloadCancelled()
            on_progress(Progress(stage="processing", title=str((status.get("info_dict") or {}).get("title") or "")))

        options: dict = {
            "format": (
                self._video_format(value)
                if kind == "video"
                else "bestaudio/worst[acodec!=none]/b[height<=360]/b"
            ),
            "outtmpl": {"default": "media.%(ext)s"},
            "paths": {"home": str(workdir), "temp": str(workdir)},
            "noplaylist": True,
            "playlist_items": "1",
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "no_color": True,
            "nocheckcertificate": False,
            "cachedir": False,
            "trim_file_name": 70,
            "windowsfilenames": True,
            "overwrites": True,
            "continuedl": False,
            "retries": 1,
            "fragment_retries": 2,
            "skip_unavailable_fragments": False,
            "extractor_retries": 1,
            "file_access_retries": 1,
            "socket_timeout": self.settings.request_timeout,
            "concurrent_fragment_downloads": 4,
            "progress_hooks": [hook],
            "postprocessor_hooks": [pp_hook],
            "ignoreerrors": False,
            "external_downloader": "native",
            "external_downloader_args": {"ffmpeg_i": ["-protocol_whitelist", "file,pipe"]},
            "postprocessor_args": {
                f"{pp}+ffmpeg_i": ["-protocol_whitelist", "file,pipe"]
                for pp in ("merger", "extractaudio", "metadata", "fixupm3u8", "fixupm4a",
                           "fixupstretched", "fixupduration", "fixupduplicatemoov", "fixuptimestamp")
            },
            "proxy": "",
            "writethumbnail": False,
            "postprocessors": [],
        }

        if self.ffmpeg:
            options["ffmpeg_location"] = self.ffmpeg
        if self.js_runtime is not None:
            options["js_runtimes"] = self.js_runtime

        if self.settings.proxy and platform != GENERIC:
            options["proxy"] = self.settings.proxy

        if kind == "video":
            options["merge_output_format"] = "mp4/mkv"
        else:
            options["prefer_ffmpeg"] = True
            options["keepvideo"] = True
            options["postprocessors"].append(
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": str(value),
                }
            )
            options["postprocessors"].append({"key": "FFmpegMetadata", "add_metadata": True})

        return options

    @staticmethod
    def _estimate_size(info: dict) -> int:
        formats = info.get("requested_formats") or []
        if not formats:
            return int(info.get("filesize") or info.get("filesize_approx") or 0)
        total = 0
        for fmt in formats:
            size = int(fmt.get("filesize") or fmt.get("filesize_approx") or 0)
            if not size:
                return 0
            total += size
        return total

    def _fetch_ytdlp(
        self,
        *,
        url: str,
        platform: str,
        kind: str,
        value: int,
        workdir: Path,
        on_progress: ProgressCallback,
        cancel: threading.Event,
        force_generic: bool = False,
        auto_fit: bool = False,
    ) -> MediaResult:
        options = self._base_options(
            platform=platform,
            kind=kind,
            value=value,
            workdir=workdir,
            on_progress=on_progress,
            cancel=cancel,
        )
        if platform == "threads":
            options.setdefault("http_headers", {})["Referer"] = "https://www.threads.com/"
        elif platform == "rutube":
            options.setdefault("http_headers", {})["Referer"] = "https://rutube.ru/"

        try:
            with MediaDL(options) as ydl:
                if platform == GENERIC:
                    from .webpage import PageIE
                    ydl.add_info_extractor(PageIE())
                if cookie := self._cookiefile(platform):
                    # Загружаем в память. yt-dlp не должен перезаписывать один
                    # общий файл при одновременных скачиваниях.
                    ydl.cookiejar.load(cookie, ignore_discard=True, ignore_expires=False)
                if kind == "video" and auto_fit:
                    ydl.choose_for_telegram(platform, self.settings.max_upload_bytes)
                info = ydl.extract_info(url, download=True, force_generic_extractor=force_generic)
                if not info:
                    raise DownloadFailed("Площадка не вернула информацию о видео.")
                if "entries" in info:
                    entries = [entry for entry in (info.get("entries") or []) if entry]
                    if not entries:
                        raise DownloadFailed("Плейлист пуст или недоступен.")
                    info = entries[0]
                path = self._locate_download(ydl, info, workdir, kind)
        except (DownloadCancelled, FileTooLarge, DownloadFailed):
            raise
        except Exception as exc:
            raise self._translate(exc, platform) from exc

        max_bytes = self.settings.max_upload_bytes
        size = path.stat().st_size
        if size > max_bytes and kind == "audio":
            fitted = self._fit_audio_size(workdir, path, value)
            if fitted is not None:
                path = fitted
                size = path.stat().st_size
        if size > max_bytes:
            raise FileTooLarge(size, max_bytes, retry_lower=(info.get("height") or 0) > 720)

        if kind == "video" and (platform == GENERIC or not info.get("height") or not info.get("width")):
            self._probe_video(path, info, required=platform == GENERIC)
        duration = info.get("duration")
        return MediaResult(
            path=path,
            kind=kind,
            platform=platform,
            title=str(info.get("title") or path.stem),
            source_url=url,
            size=path.stat().st_size,
            uploader=str(info.get("uploader") or info.get("channel") or ""),
            duration=int(float(duration)) if duration else None,
            width=info.get("width"),
            height=info.get("height"),
        )

    @staticmethod
    def _locate_download(ydl, info: dict, workdir: Path, kind: str) -> Path:
        if kind == "audio":
            mp3_files = sorted(
                (p for p in workdir.glob("*.mp3") if not p.is_symlink() and p.is_file() and p.stat().st_size > 0),
                key=lambda p: p.stat().st_mtime,
            )
            if mp3_files:
                return mp3_files[-1]

        candidates: list[Path] = []
        for download in info.get("requested_downloads") or []:
            if filepath := download.get("filepath"):
                candidates.append(Path(filepath))
        if filepath := info.get("filepath"):
            candidates.append(Path(filepath))
        try:
            candidates.append(Path(ydl.prepare_filename(info)))
        except Exception:  # noqa: BLE001 - prepare_filename может падать на странных info
            pass

        for candidate in candidates:
            if (candidate.resolve().parent == workdir.resolve() and not candidate.is_symlink()
                    and candidate.is_file() and candidate.stat().st_size > 0):
                return candidate

        suffixes = {".mp3"} if kind == "audio" else _VIDEO_SUFFIXES
        files = [
            path
            for path in workdir.iterdir()
            if not path.is_symlink() and path.is_file() and path.suffix.lower() in suffixes
            and path.stat().st_size > 0
        ]
        if files:
            return max(files, key=lambda p: p.stat().st_mtime)

        raise DownloadFailed("После скачивания не найден готовый файл.")

    def _probe_video(self, path: Path, info: dict, *, required: bool) -> None:
        """У прямых ссылок часто нет метаданных. Проверяем реальный тип и размер кадра."""
        probe = Path(self.ffmpeg).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe") if self.ffmpeg else None
        command = str(probe) if probe and probe.is_file() else shutil.which("ffprobe")
        if not command:
            if required:
                raise DownloadFailed("Для проверки видео с этого сайта нужен ffprobe.")
            return
        try:
            result = subprocess.run(
                [command, "-v", "error", "-protocol_whitelist", "file,pipe",
                 "-select_streams", "V:0", "-show_entries",
                 "stream=width,height:format=duration,format_name", "-of", "json", str(path)],
                capture_output=True, check=True, timeout=12,
            )
            data = json.loads(result.stdout)
            stream = data["streams"][0]
            fmt = data.get("format", {})
            if fmt.get("format_name", "").endswith("_pipe") or fmt.get("format_name") in {
                "image2", "image2pipe", "gif", "apng", "hls", "dash", "concat",
            }:
                raise ValueError("not a video file")
            info.update(width=int(stream["width"]), height=int(stream["height"]))
            if not info.get("duration") and fmt.get("duration"):
                info["duration"] = float(fmt["duration"])
        except (OSError, subprocess.SubprocessError, KeyError, IndexError, TypeError, ValueError) as exc:
            if required:
                raise DownloadFailed("По ссылке нет доступного видео. Проверьте страницу или пришлите прямую ссылку.") from exc

    def _translate(self, exc: BaseException, platform: str) -> DownloadFailed:
        cause = _find_cause(exc, (DownloadCancelled, FileTooLarge, DownloadFailed))
        if isinstance(cause, DownloadFailed):
            return cause
        if isinstance(cause, DownloadCancelled):
            raise cause

        text = str(exc)

        marker = re.search(r"DL_TOO_LARGE:(\d+):(\d+)", text, re.IGNORECASE)
        if marker:
            return FileTooLarge(int(marker.group(1)), int(marker.group(2)))
        if "DL_CANCELLED" in text.upper():
            raise DownloadCancelled()

        return DownloadFailed(_friendly_error(text, platform), technical=text[:2000])

    # ------------------------------------------------------------- Threads

    def _fetch_threads(
        self,
        *,
        url: str,
        kind: str,
        quality: int,
        workdir: Path,
        on_progress: ProgressCallback,
        cancel: threading.Event,
        auto_fit: bool = False,
    ) -> MediaResult:
        media = self._threads.resolve(url)
        on_progress(Progress(stage="processing", title=media.title))

        max_bytes = self.settings.max_upload_bytes
        target = workdir / "threads.mp4"

        def direct_progress(downloaded: int, total: int) -> None:
            on_progress(
                Progress(
                    stage="downloading",
                    downloaded=downloaded,
                    total=total,
                    title=media.title,
                )
            )

        path, version = self._threads.download(
            media,
            target,
            max_bytes=max_bytes,
            cancel=cancel,
            on_progress=direct_progress,
            max_height=quality if kind == "video" else 0,
            allow_quality_fallback=(kind != "video" or auto_fit),
        )

        if kind == "audio":
            if not self.ffmpeg:
                raise DownloadFailed(
                    "Для извлечения MP3 из Threads нужен ffmpeg. Установите его и перезапустите бота."
                )
            audio = workdir / "threads.mp3"
            self._extract_audio(path, audio, quality)
            if audio.stat().st_size > max_bytes:
                fitted = self._fit_audio_size(workdir, audio, quality)
                if fitted is not None:
                    audio = fitted
            path.unlink(missing_ok=True)
            path = audio

        size = path.stat().st_size
        if size > max_bytes:
            raise FileTooLarge(size, max_bytes)

        return MediaResult(
            path=path,
            kind=kind,
            platform="threads",
            title=media.title,
            source_url=url,
            size=size,
            uploader=media.author,
            duration=media.duration,
            width=version.width or None,
            height=version.height or None,
        )

    def _fit_audio_size(self, workdir: Path, current: Path, bitrate: int) -> Path | None:
        """Перекодирует MP3 в меньший битрейт, если исходник остался на диске."""
        sources = [
            path
            for path in workdir.iterdir()
            if path.is_file()
            and path != current
            and path.suffix.lower()
            in {".webm", ".m4a", ".opus", ".ogg", ".aac", ".mp4", ".mkv", ".flac"}
        ]
        if not sources:
            return None
        source = max(sources, key=lambda path: path.stat().st_size)

        limit = self.settings.max_upload_bytes
        for kbps in (value for value in AUDIO_BITRATES if value < bitrate):
            target = workdir / f"audio_{kbps}.mp3"
            try:
                self._extract_audio(source, target, kbps)
            except DownloadFailed:
                continue
            if target.stat().st_size <= limit:
                current.unlink(missing_ok=True)
                return target
            target.unlink(missing_ok=True)
        return None

    def _extract_audio(self, source: Path, target: Path, bitrate: int) -> None:
        command = [
            self.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(source),
            "-vn",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-b:a",
            f"{bitrate}k",
            str(target),
        ]
        result = subprocess.run(command, capture_output=True, timeout=600)
        if result.returncode != 0 or not target.exists() or target.stat().st_size == 0:
            target.unlink(missing_ok=True)
            raise DownloadFailed(
                "Не удалось извлечь аудио из видео.",
                technical=result.stderr.decode("utf-8", "replace")[:500],
            )
