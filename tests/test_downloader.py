from __future__ import annotations

import threading

import pytest

from mediagrab.config import Settings
from mediagrab.downloader import Downloader, _friendly_error
from mediagrab.errors import FileTooLarge


def make_settings(tmp_path) -> Settings:
    return Settings(
        bot_token="",
        download_dir=tmp_path / "dl",
        data_dir=tmp_path / "data",
        cookies_dir=tmp_path / "cookies",
        max_upload_mb=50,
        max_concurrent=1,
        rate_limit_sec=0,
        default_video_height=720,
        default_audio_kbps=192,
        proxy=None,
        local_api_url=None,
        log_level="INFO",
        ffmpeg_path=None,
        js_runtime="none",
        threads_enabled=True,
    )


def test_video_ladder_descends() -> None:
    assert Downloader._ladder("video", 720) == [720, 480, 360, 240, 144]
    assert Downloader._ladder("video", 1080)[0] == 1080
    assert Downloader._ladder("video", 100)[-1] == 144


def test_audio_ladder_descends() -> None:
    assert Downloader._ladder("audio", 192) == [192, 128, 96, 64]
    assert Downloader._ladder("audio", 320)[0] == 320


def test_video_format_limits_height(tmp_path) -> None:
    downloader = Downloader(make_settings(tmp_path))
    selector = downloader._video_format(720)
    assert "height<=?720" in selector
    assert "avc1" not in selector


def test_audio_options_use_requested_bitrate(tmp_path) -> None:
    downloader = Downloader(make_settings(tmp_path))
    options = downloader._base_options(
        platform="youtube",
        kind="audio",
        value=128,
        workdir=tmp_path / "dl",
        on_progress=lambda _: None,
        cancel=threading.Event(),
    )
    audio_pp = [pp for pp in options["postprocessors"] if pp["key"] == "FFmpegExtractAudio"]
    assert audio_pp and audio_pp[0]["preferredquality"] == "128"
    assert options["format"].startswith("bestaudio/")


def test_estimate_size_sums_formats() -> None:
    info = {
        "requested_formats": [
            {"filesize": 10},
            {"filesize_approx": 5},
        ]
    }
    assert Downloader._estimate_size(info) == 15
    assert Downloader._estimate_size({"requested_formats": [{"filesize": 10}, {}]}) == 0
    assert Downloader._estimate_size({"filesize": 7}) == 7


def test_auto_uses_highest_fitting_video_and_audio_pair(tmp_path):
    from mediagrab.downloader import MediaDL
    from mediagrab.quality import fit_selector

    downloader = Downloader(make_settings(tmp_path))
    downloader.ffmpeg = "ffmpeg"
    formats = [
        dict(format_id="4k", height=2160, vcodec="vp9", acodec="none", filesize=100),
        dict(format_id="hd", height=1080, vcodec="vp9", acodec="none", filesize=46),
        dict(format_id="sd", height=720, vcodec="avc1", acodec="aac", filesize=25),
        dict(format_id="big", vcodec="none", acodec="aac", filesize=6, abr=256),
        dict(format_id="small", vcodec="none", acodec="aac", filesize=3, abr=128),
    ]
    for fmt in formats:
        fmt.update(url="https://example.com/" + fmt["format_id"] + ".mp4", ext="mp4")
    with MediaDL({"format": downloader._video_format(0), "quiet": True}) as ydl:
        ydl.format_selector = fit_selector(ydl.format_selector, 50)
        info = ydl.process_ie_result({"id": "test", "title": "test", "formats": formats}, download=False)
    assert [f["format_id"] for f in info["requested_formats"]] == ["hd", "small"]


def test_auto_oversized_stops_before_transfer():
    from mediagrab.quality import fit_selector
    def reject(ctx):
        pytest.fail("oversized formats should never be selected")
    with pytest.raises(FileTooLarge) as info:
        list(fit_selector(reject, 10)({"formats": [{"filesize": 30}, {"filesize": 20}]}))
    assert info.value.size == 20


def test_generic_never_receives_session_or_proxy(tmp_path):
    settings = make_settings(tmp_path)
    settings.cookies_dir.mkdir()
    (settings.cookies_dir / "cookies.txt").write_text("mock")
    settings.proxy = "http://127.0.0.1:7890"
    downloader = Downloader(settings)
    assert downloader._cookiefile("generic") is None
    options = downloader._base_options(platform="generic", kind="video", value=0, workdir=tmp_path,
                                       on_progress=lambda _: None, cancel=threading.Event())
    assert "cookiefile" not in options and options["proxy"] == ""
    assert options["writethumbnail"] is False
    options["progress_hooks"][0]({"status": "downloading", "downloaded_bytes": 100,
                                  "total_bytes_estimate": 200 * 1024 * 1024})


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("Sign in to confirm you're not a bot", "cookies"),
        ("ERROR: Login required", "cookies"),
        ("This video is private", "приватный"),
        ("Unsupported URL: https://x", "не распознана"),
        ("HTTP Error 429: Too Many Requests", "cookies"),
        ("No video formats found", "формат"),
    ],
)
def test_friendly_error_mapping(text: str, needle: str) -> None:
    assert needle.lower() in _friendly_error(text, "youtube").lower()


def test_file_too_large_marker() -> None:
    exc = FileTooLarge(100 * 1024 * 1024, 50 * 1024 * 1024)
    assert str(exc) == "DL_TOO_LARGE:104857600:52428800"
    assert "лимит" in exc.user_message


def test_stream_without_content_length_stops_at_limit(tmp_path) -> None:
    downloader = Downloader(make_settings(tmp_path))
    options = downloader._base_options(
        platform="rutube", kind="video", value=720,
        workdir=tmp_path / "dl", on_progress=lambda _: None,
        cancel=threading.Event(),
    )
    with pytest.raises(FileTooLarge):
        options["progress_hooks"][0]({
            "status": "downloading", "downloaded_bytes": 51 * 1024 * 1024,
        })


@pytest.mark.parametrize("platform", ["rutube", "tiktok"])
def test_platform_error_includes_actionable_advice(platform):
    message = _friendly_error("Unexpected response", platform)
    assert platform.lower() in message.lower()
    assert "PROXY_URL" in message


def test_best_video_prefers_higher_resolution_over_mp4(tmp_path):
    import yt_dlp

    downloader = Downloader(make_settings(tmp_path))
    downloader.ffmpeg = "ffmpeg"
    formats = [
        {"format_id": "h264-720", "url": "https://example.com/720.mp4",
         "ext": "mp4", "height": 720, "vcodec": "avc1", "acodec": "none"},
        {"format_id": "vp9-2160", "url": "https://example.com/2160.webm",
         "ext": "webm", "height": 2160, "vcodec": "vp9", "acodec": "none"},
        {"format_id": "audio", "url": "https://example.com/a.m4a",
         "ext": "m4a", "vcodec": "none", "acodec": "mp4a", "abr": 128},
    ]
    for quality, expected in [(0, "vp9-2160"), (2160, "vp9-2160"), (1080, "h264-720")]:
        with yt_dlp.YoutubeDL({"format": downloader._video_format(quality), "quiet": True}) as ydl:
            result = ydl.process_ie_result({
                "id": "test", "title": "test", "formats": formats,
            }, download=False)
        assert result["requested_formats"][0]["format_id"] == expected


@pytest.mark.parametrize("quality", [0, 2160, 1080])
def test_oversized_video_never_retries_at_lower_quality(tmp_path, monkeypatch, quality):
    downloader = Downloader(make_settings(tmp_path))
    downloader.ffmpeg = "ffmpeg"
    calls = []

    def oversized(**kwargs):
        calls.append(kwargs["value"])
        raise FileTooLarge(60 * 1024 * 1024, 50 * 1024 * 1024)

    monkeypatch.setattr(downloader, "_fetch_ytdlp", oversized)
    with pytest.raises(FileTooLarge):
        downloader.fetch(url="https://youtu.be/test", platform="youtube", kind="video",
                         quality=quality, workdir=tmp_path / "dl",
                         on_progress=lambda _: None, cancel=threading.Event())
    assert calls == [quality]
