"""Тексты интерфейса и подписи к медиа."""

from __future__ import annotations

import html

from .errors import BotError
from .links import is_public_url
from .quality import video_quality_label
from .utils import clamp_text, human_duration, human_size

PLATFORM_LABELS: dict[str, str] = {
    "youtube": "YouTube",
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "threads": "Threads",
    "x": "X (Twitter)",
    "rutube": "Rutube",
    "vk": "VK Video",
    "generic": "Веб-сайт",
}

PLATFORM_ICONS: dict[str, str] = {
    "youtube": "▶️",
    "instagram": "📸",
    "tiktok": "🎵",
    "threads": "🧵",
    "x": "✖️",
    "rutube": "🎥",
    "vk": "🅥",
    "generic": "🔗",
}

PLATFORM_LIST = "\n".join(
    f"{PLATFORM_ICONS[key]} {label}" for key, label in PLATFORM_LABELS.items()
)

WELCOME = (
    "<b>MediaGrab</b>\n\nПришлите ссылку на видео. В личном чате сразу начну "
    "скачивание и подберу лучшее качество для одного файла.\n\n"
    "/choose ссылка — выбрать качество\n"
    "/best ссылка — только максимум\n"
    "/audio ссылка — получить MP3\n"
    "/settings — настройки · /help — помощь"
)


def help_text(max_upload_mb: int) -> str:
    return (
        "<b>Как пользоваться</b>\n"
        "Отправьте одну ссылку на пост, страницу с видео или сам файл. В личном "
        "чате загрузка начнётся сразу. В группе появится меню.\n\n"
        f"По умолчанию выберу лучшее качество, которое помещается в {max_upload_mb} МБ. "
        "Видео не перекодирую. Если сайт скрывает размер, он может выясниться только "
        "при скачивании.\n\n"
        "Некоторые сайты требуют входа или не дают прямого доступа к видео. "
        "DRM, прямые эфиры и загрузку целых плейлистов не поддерживаю.\n\n"
        "<b>Команды</b>\n"
        "/choose ссылка — выбрать качество вручную\n"
        "/best ссылка — максимум без снижения качества\n"
        "/audio ссылка — MP3\n"
        "/settings — качество по умолчанию\n"
        "/cancel — отменить свои загрузки"
    )


SETTINGS_TITLE = "<b>⚙️ Настройки</b>\n\nВыберите значения по умолчанию:"


def settings_text(video_height: int, audio_kbps: int, send_as_document: bool) -> str:
    doc = "да" if send_as_document else "нет"
    return (
        f"{SETTINGS_TITLE}\n\n"
        f"🎬 Видео: <b>{video_quality_label(video_height)}</b>\n"
        f"🎵 Аудио: <b>{audio_kbps} kbps</b>\n"
        f"📎 Отправлять видео файлом: <b>{doc}</b>"
    )


def link_card(platform: str, url: str, *, ignored: int = 0) -> str:
    label = PLATFORM_LABELS.get(platform, platform)
    icon = PLATFORM_ICONS.get(platform, "🔗")
    link = f'<a href="{html.escape(url, quote=True)}">ссылка</a>' if len(url) <= 800 else ""
    text = f"{icon} <b>{label}</b> {link}\n\nЧто скачать?"
    if ignored:
        text += f"\n\n<i>Остальные ссылки в сообщении пропущены ({ignored}).</i>"
    return text


def status_text(platform: str, kind: str, stage: str) -> str:
    label = PLATFORM_LABELS.get(platform, platform)
    what = "видео" if kind == "video" else "аудио"
    return f"<b>{label}</b> · {what}\n{stage}"


def build_caption(
    *,
    title: str,
    uploader: str,
    duration: int | None,
    platform: str,
    size: int,
    source_url: str,
    kind: str,
    width: int | None = None,
    height: int | None = None,
) -> str:
    label = PLATFORM_LABELS.get(platform, platform)
    parts: list[str] = []
    if uploader:
        parts.append(html.escape(clamp_text(uploader, 60)))
    if duration:
        parts.append(human_duration(duration))
    if kind == "video" and width and height:
        parts.append(f"{int(width)}×{int(height)}")
    parts.append(human_size(size))
    parts.append(label)

    title = clamp_text(title or "Без названия", 180)
    caption = f"<b>{html.escape(title)}</b>\n" + " · ".join(parts)
    if kind == "video" and len(source_url) <= 800 and is_public_url(source_url):
        caption += f'\n<a href="{html.escape(source_url, quote=True)}">Источник</a>'
    return caption


def error_text(exc: BotError) -> str:
    return f"❌ {html.escape(exc.user_message)}"


UNSUPPORTED_LINK = (
    "Пришлите публичную ссылку на страницу с видео или сам файл. "
    "Например, https://example.org/video.mp4"
)

PRIVATE_BOT = "🔒 Этот бот приватный."

CANCELLED = "⏹ Загрузка отменена."

NOTHING_TO_CANCEL = "Нет активных загрузок."

NO_FFMPEG = (
    "Для MP3 и склейки видео нужен ffmpeg. Установите его и перезапустите бота "
    "(см. README)."
)
