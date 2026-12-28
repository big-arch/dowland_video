from __future__ import annotations

from pathlib import Path

import pytest

from mediagrab.config import Settings
from mediagrab.links import (
    detect_platform,
    extract_urls,
    is_playlist_url,
    normalize_url,
    is_public_url,
)


def test_normalize_strips_youtube_tracking_and_playlist() -> None:
    url = normalize_url(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL123&index=2&si=track"
    )
    assert url == "https://youtube.com/watch?v=dQw4w9WgXcQ"


def test_normalize_short_youtube() -> None:
    assert normalize_url("youtu.be/abcDEF123?t=42") == "https://youtu.be/abcDEF123?t=42"


def test_normalize_instagram_reel() -> None:
    url = normalize_url("https://www.instagram.com/reel/C1abc/?igsh=xyz&utm_source=ig")
    assert url == "https://instagram.com/reel/C1abc"


def test_normalize_tiktok_short() -> None:
    assert normalize_url("https://vm.tiktok.com/ZMabc/") == "https://vm.tiktok.com/ZMabc"


def test_normalize_strips_www_and_keeps_path() -> None:
    assert (
        normalize_url("https://www.rutube.ru/video/12345/") == "https://rutube.ru/video/12345"
    )


def test_rutube_preserves_private_access_key() -> None:
    url = normalize_url(
        "https://rutube.ru/video/c3371d06e8588b1d3a45e22e2d629f6e/"
        "?utm_source=embed&t=4&p=access-key"
    )
    assert url == "https://rutube.ru/video/c3371d06e8588b1d3a45e22e2d629f6e?p=access-key"


def test_rutube_mobile_shorts_normalized() -> None:
    assert normalize_url("https://m.rutube.ru/shorts/abc/?p=key") == (
        "https://rutube.ru/video/abc?p=key"
    )


def test_normalize_vk_video_ext_keeps_ids() -> None:
    url = normalize_url("https://vk.com/video_ext.php?oid=-123&id=456&hash=abc&hd=2")
    assert "oid=-123" in url
    assert "id=456" in url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://youtube.com/watch?v=1", "youtube"),
        ("https://music.youtube.com/watch?v=1", "youtube"),
        ("https://youtu.be/1", "youtube"),
        ("https://www.instagram.com/reel/1/", "instagram"),
        ("https://vm.tiktok.com/ZM1/", "tiktok"),
        ("https://www.threads.com/@a/post/1", "threads"),
        ("https://threads.net/@a/post/1", "threads"),
        ("https://x.com/a/status/1", "x"),
        ("https://twitter.com/a/status/1", "x"),
        ("https://rutube.ru/video/1/", "rutube"),
        ("https://vk.com/video-1_2", "vk"),
        ("https://vkvideo.ru/video-1_2", "vk"),
        ("https://example.com/video", None),
        ("https://notyoutube.com/watch?v=1", None),
    ],
)
def test_detect_platform(url: str, expected: str | None) -> None:
    assert detect_platform(url) == expected


def test_extract_urls_from_text_with_punctuation() -> None:
    text = "Смотри: https://youtu.be/abc?t=10, и ещё (https://www.tiktok.com/@u/video/1)."
    urls = extract_urls(text)
    assert urls[0] == "https://youtu.be/abc?t=10"
    assert urls[1] == "https://www.tiktok.com/@u/video/1"


def test_normalized_tiktok_url_matches_extractor():
    from yt_dlp.extractor.tiktok import TikTokIE

    url = normalize_url("https://tiktok.com/@busterenko_/video/7696535245524471061")
    assert TikTokIE.suitable(url)


def test_extract_bare_domain() -> None:
    assert extract_urls("rutube.ru/video/abc/")[0] == "https://rutube.ru/video/abc"


def test_extract_rejects_garbage() -> None:
    assert extract_urls("просто текст без ссылок") == []
    assert extract_urls("https://") == []


def test_playlist_detection() -> None:
    assert is_playlist_url("https://youtube.com/playlist?list=PL1")
    assert not is_playlist_url("https://youtube.com/watch?v=1&list=PL1")
    assert is_playlist_url("https://rutube.ru/playlist/123/")


def test_normalize_keeps_playlist_id() -> None:
    url = normalize_url("https://www.youtube.com/playlist?list=PL1&si=track")
    assert url == "https://youtube.com/playlist?list=PL1"
    assert is_playlist_url(url)


def test_generic_links_preserve_signatures_and_order() -> None:
    url = "http://www.example.com/video(1)/?sig=a%2fb+z&sig=2#chapter-2"
    assert extract_urls(f"{url} https://youtu.be/1 {url}") == [url, "https://youtu.be/1"]
    assert extract_urls("см. (site.example/path(1)).") == ["https://site.example/path(1)"]
    assert normalize_url("example.org/v?next=https://example.net") == "https://example.org/v?next=https://example.net"


@pytest.mark.parametrize("url", [
    "file:///etc/hosts", "ftp://example.org/test", "http://localhost/a",
    "https://127.0.0.1/", "https://[::1]/", "https://[::ffff:192.168.1.1]/",
    "http://169.254.169.254/a", "http://2130706433", "http://0x7f.1", "http://192.168.1.5/",
    "http://example.com@localhost/a", "http://user:pw@www.example.org/", "http://printer.local",
    "http://[::", "http://example.org:70000/", "http://foo.internal:8888",
    "https://example.org/#__youtubedl_smuggle=abc", "http://198.18.1.14/",
])
def test_reject_local_and_non_web_addresses(url: str) -> None:
    assert not is_public_url(url)
    assert normalize_url(url) is None


def test_settings_limit_depends_on_local_api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("MAX_UPLOAD_MB", raising=False)
    monkeypatch.delenv("TELEGRAM_LOCAL_API_URL", raising=False)
    assert Settings.from_env().max_upload_mb == 50

    monkeypatch.setenv("TELEGRAM_LOCAL_API_URL", "http://127.0.0.1:8081")
    assert Settings.from_env().max_upload_mb == 2000


def test_drop_pending_updates_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DROP_PENDING_UPDATES", "false")
    assert Settings.from_env().drop_pending_updates is False

    monkeypatch.setenv("DROP_PENDING_UPDATES", "true")
    assert Settings.from_env().drop_pending_updates is True


@pytest.mark.parametrize("local_api,requested,expected", [
    ("", "500", 50),
    ("http://127.0.0.1:8081", "500", 500),
    ("http://127.0.0.1:8081", "3000", 2000),
    ("", "20", 20),
])
def test_upload_limit_respects_api(monkeypatch, local_api, requested, expected):
    monkeypatch.setenv("TELEGRAM_LOCAL_API_URL", local_api)
    monkeypatch.setenv("MAX_UPLOAD_MB", requested)
    assert Settings.from_env().max_upload_mb == expected
