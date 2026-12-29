"""Запасной разбор страниц с прямыми ссылками на видео без плеера."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from yt_dlp.extractor.generic import GenericIE

from .links import is_public_url

_VIDEO = (".mp4", ".webm", ".mkv", ".m4v", ".mov")
_HEIGHT = re.compile(r"(?<!\d)(?:(\d{3,4})p|(?:\d{3,5})[×x](\d{3,4})|([48])k)(?![a-z\d])", re.I)


def _height(text: str) -> int | None:
    if match := _HEIGHT.search(text):
        if match[3]:
            return int(match[3]) * 540
        return int(match[1] or match[2])
    return None


class DownloadLinks(HTMLParser):
    """Собирает только прямые файлы. Не переходит по страницам и не исполняет JS."""

    def __init__(self, url: str) -> None:
        super().__init__()
        self.page = urlsplit(url)
        self.base = url
        self.items: dict[str, tuple[int, int | None]] = {}
        self.current: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag not in {"a", "link", "base"} or len(self.items) >= 64:
            return
        props = {k: v or "" for k, v in attrs}
        if tag == "a":
            self.current = None
        href = props.get("href", "").strip()
        if not href or href.startswith("#") or len(href) > 8192:
            return
        try:
            url = urljoin(self.base, href)
        except ValueError:
            return
        if not is_public_url(url):
            return
        if tag == "base":
            self.base = url
            return
        path = urlsplit(url).path.lower()
        if not path.endswith(_VIDEO):
            return
        if tag == "link":
            if props.get("as", "").lower() != "video" or "preload" not in props.get("rel", "").lower().split():
                return
            priority = 1
        else:
            priority = 2 if "download" in props else 0
            self.current = url
        label = " ".join(props.get(key, "") for key in ("title", "aria-label", "download"))
        quality = props.get("data-height") or props.get("data-quality") or ""
        height = int(quality) if re.fullmatch(r"[0-9]{3,4}", quality) else _height(f"{quality} {label} {path}")
        prev, previous_height = self.items.get(url, (0, None))
        self.items[url] = max(priority, prev), height or previous_height

    def handle_data(self, text):
        if self.current and (found := _height(text)):
            priority, height = self.items[self.current]
            self.items[self.current] = priority, height or found

    def handle_endtag(self, tag):
        if tag == "a":
            self.current = None

    def formats(self) -> list[dict]:
        if not self.items:
            return []
        priority = max(p for p, _ in self.items.values())
        candidates = [(u, h) for u, (p, h) in self.items.items() if p == priority]
        # Несколько роликов без обозначения качества не считаем дорожками одного видео.
        if not all(h for _, h in candidates):
            candidates = candidates[:1]
        result = []
        for i, (url, height) in enumerate(candidates):
            parts = urlsplit(url)
            same = (parts.scheme, parts.netloc) == (self.page.scheme, self.page.netloc)
            ref = (self.page._replace(fragment="").geturl() if same
                   else f"{self.page.scheme}://{self.page.netloc}/")
            no_ref = self.page.scheme == "https" and parts.scheme == "http"
            result.append({
                "format_id": f"link-{i}", "url": url, "height": height,
                "http_headers": {} if no_ref else {"Referer": ref},
                "mediagrab_variants": len(candidates) > 1,
            })
        return result


class PageIE(GenericIE):
    """Локальное расширение GenericIE для одного экземпляра загрузчика."""

    @classmethod
    def ie_key(cls):
        return GenericIE.ie_key()

    def _extract_embeds(self, url, webpage, **kwargs):
        entries = list(super()._extract_embeds(url, webpage, **kwargs))
        if entries:
            return entries
        base = getattr(kwargs.get("urlh"), "url", None) or url
        if not is_public_url(base):
            return []
        parser = DownloadLinks(base)
        try:
            parser.feed(webpage[:2_000_000])
        except (ValueError, AssertionError):
            return []
        formats = parser.formats()
        return [{"formats": formats}] if formats else []
