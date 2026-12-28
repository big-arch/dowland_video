"""Разбор ссылок без сетевых запросов в обработчике Telegram."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

GENERIC = "generic"

# площадка -> домены (совпадение по хосту или поддомену)
PLATFORM_HOSTS: dict[str, tuple[str, ...]] = {
    "youtube": ("youtube.com", "youtu.be", "youtube-nocookie.com"),
    "instagram": ("instagram.com", "instagr.am", "ddinstagram.com"),
    "tiktok": ("tiktok.com",),
    "threads": ("threads.com", "threads.net"),
    "x": ("x.com", "twitter.com", "t.co"),
    "rutube": ("rutube.ru",),
    "vk": ("vk.com", "vk.ru", "vkvideo.ru"),
}

# какие query-параметры имеет смысл сохранять
_KEEP_QUERY: dict[str, set[str]] = {
    "youtube": {"v", "t", "start"},
    "rutube": {"p"},
    "vk": {"oid", "id", "z", "t", "hd", "hash", "access_key", "list"},
}

_URL_RE = re.compile(
    r"(?<![\w./@-])(?:https?://|www\.|(?:[\w-]+\.)+[\w-]{2,63}/)[^\s<>\"«»]+",
    re.IGNORECASE,
)
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.I)
_LOCAL_SUFFIXES = ("localhost", "local", "localdomain", "internal", "lan", "home.arpa")


def public_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return public_address(str(ip.ipv4_mapped))
        if ip.sixtofour or ip.teredo or ip.is_site_local or ip.scope_id:
            return False
        if ip in ipaddress.ip_network("64:ff9b::/96"):
            return public_address(str(ipaddress.IPv4Address(int(ip) & 0xffffffff)))
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def public_host(host: str) -> bool:
    """Проверка самого имени. Фактические адреса проверяются при подключении."""
    host = host.lower().rstrip(".")
    if not host or "%" in host:
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return public_address(host)
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return False
    labels = ascii_host.split(".")
    return (
        len(ascii_host) <= 253 and len(labels) >= 2
        and all(_HOST_LABEL.fullmatch(label) for label in labels)
        and not re.fullmatch(r"(?:0x[0-9a-f]+|\d+)", labels[-1])
        and not any(_host_matches(ascii_host, suffix) for suffix in _LOCAL_SUFFIXES)
    )


def is_public_url(url: str) -> bool:
    if not url or len(url) > 8192 or re.search(r"[\x00-\x20\x7f\\]", url):
        return False
    try:
        parts = urlsplit(url)
        return (
            parts.scheme in {"http", "https"} and parts.username is None
            and parts.port != 0 and public_host(parts.hostname or "")
            and "__youtubedl_smuggle" not in parts.fragment.lower()
            and not any(key.lower() == "__youtubedl_smuggle"
                        for key, _ in parse_qsl(parts.fragment, keep_blank_values=True))
        )
    except ValueError:
        return False


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def detect_platform(url: str) -> str | None:
    """Возвращает ключ площадки или None."""
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    if not host:
        return None
    for platform, domains in PLATFORM_HOSTS.items():
        if any(_host_matches(host, domain) for domain in domains):
            return platform
    return None


def normalize_url(raw: str) -> str | None:
    """Чистит ссылку: схема, www, tracking-параметры, хвостовая пунктуация."""
    raw = (raw or "").strip().strip("<>\"'")
    if not raw:
        return None
    if raw.startswith("//"):
        raw = "https:" + raw
    elif not re.match(r"^[a-z][a-z0-9+.-]*://", raw, re.I):
        raw = "https://" + raw.lstrip("/")

    if not is_public_url(raw):
        return None
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower().rstrip(".")
    platform = detect_platform(raw)
    # CDN и другие сайты подписывают путь, параметры (включая порядок и
    # кодировку), а иногда и имя www. Не пересобираем такие ссылки.
    if not platform or parts.path.lower().endswith(
        (".mp4", ".webm", ".mov", ".mkv", ".m4v", ".m3u8", ".mpd", ".mp3", ".m4a")
    ):
        return raw
    if host.startswith("www."):
        host = host[4:]

    keep = _KEEP_QUERY.get(platform, set())
    if platform == "youtube" and parts.path.rstrip("/") == "/playlist":
        keep = keep | {"list"}

    query_pairs = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key in keep
    ]
    netloc = host
    # TikTokIE распознаёт полные ссылки на ролик только на www.tiktok.com.
    # Короткие vm/vt ссылки оставляем для соответствующего extractor.
    if platform == "tiktok" and host == "tiktok.com":
        netloc = "www.tiktok.com"
    if parts.port and parts.port not in (80, 443):
        netloc = f"{host}:{parts.port}"

    path = parts.path or "/"
    # yt-dlp ожидает основной домен Rutube, включая мобильные ссылки.
    if platform == "rutube":
        netloc = "rutube.ru"
        if path.startswith("/shorts/"):
            path = "/video/" + path[len("/shorts/"):]
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    return urlunsplit(("https", netloc, path, urlencode(query_pairs), ""))


def extract_urls(text: str) -> list[str]:
    """Достаёт из текста все ссылки, нормализует и отбрасывает мусор."""
    if not text:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for match in _URL_RE.finditer(text):
        candidate = match.group().rstrip(".,;:!?»\"'")
        for left, right in (("(", ")"), ("[", "]"), ("{", "}")):
            while candidate.endswith(right) and candidate.count(right) > candidate.count(left):
                candidate = candidate[:-1]
        normalized = normalize_url(candidate)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result


def is_playlist_url(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    query = dict(parse_qsl(parts.query))
    if _host_matches(host, "youtube.com") and "list" in query and "v" not in query:
        return True
    if _host_matches(host, "rutube.ru") and "/playlist/" in parts.path:
        return True
    return False
