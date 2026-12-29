"""Открытые страницы с кнопками скачивания, без учётных данных и внешней сети."""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import shutil
import subprocess
import threading

import pytest

from mediagrab import webpage
from mediagrab.downloader import Downloader
from mediagrab.webpage import DownloadLinks
from test_downloader_integration import make_settings


def parse(html):
    parser = DownloadLinks("https://pages.example.org/path/index.html?token=keep#section")
    parser.feed(html)
    return parser.formats()


def test_download_buttons_keep_signatures_and_only_send_origin_to_cdn():
    formats = parse("""
        <base href="../static/">
        <link rel="preload" as="video" href="trailer.mp4">
        <a href="sample.mp4">Preview</a>
        <a download href="clip.mp4?sig=a%2Bb&amp;q=4"><span>3840×2160</span></a>
        <a download href="//cdn.example.com/file.webm" data-quality="1080p">HD</a>
    """)
    assert [(f["height"], f["url"]) for f in formats] == [
        (2160, "https://pages.example.org/static/clip.mp4?sig=a%2Bb&q=4"),
        (1080, "https://cdn.example.com/file.webm"),
    ]
    assert formats[0]["http_headers"]["Referer"] == "https://pages.example.org/path/index.html?token=keep"
    assert formats[1]["http_headers"]["Referer"] == "https://pages.example.org/"
    assert all(f["mediagrab_variants"] for f in formats)


def test_ignore_local_addresses_scripts_invalid_and_links_to_pages():
    assert parse("""
        <a href="http://127.0.0.1/file.mp4">a</a>
        <a href="http://[invalid/video.mp4">b</a>
        <a href="https://user:pass@example.org/video.mp4">c</a>
        <a href="file:///movie.webm">d</a>
        <a href="javascript:video.mp4">e</a>
        <a href="/page?file=video.mp4">f</a>
        <script>const s = '<a href="/test.mp4">';</script>
    """) == []


@pytest.mark.parametrize("html,path,height", [
    ('<a href="/f.mp4">4K</a>', "f.mp4", 2160),
    ('<link rel="preload" as="video" href="/movie_720p_v2.mp4">', "movie_720p_v2.mp4", 720),
    ('<a href="/a.mov">A</a><a href="/b.webm">B</a>', "a.mov", None),
    ('<a href="/f.mkv">file</a><a download href="/f.mkv">1080p</a>', "f.mkv", 1080),
])
def test_single_media_link(html, path, height):
    item, = parse(html)
    assert item["url"].endswith("/" + path)
    assert item["height"] == height
    assert not item["mediagrab_variants"]


@pytest.fixture(scope="module")
def buttons(tmp_path_factory):
    root = tmp_path_factory.mktemp("buttons")
    hits = []
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            hits.append(("GET", self.path))
            super().do_GET()

        def do_HEAD(self):
            hits.append(("HEAD", self.path))
            super().do_HEAD()

    (root / "buttons.html").write_text(
        '<!DOCTYPE html><html><head><title>One movie</title></head><body>'
        '<a download href="small.mp4">360p</a>'
        '<a download href="large.mp4?x=a%2Bb&amp;v=1">720p</a>'
        '</body></html>', encoding="utf-8")
    for size, name, rate in [("640x360", "small", "600k"), ("1280x720", "large", "6000k")]:
        subprocess.run([
            "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=15",
            "-t", "2", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2",
            "-b:v", rate, "-minrate", rate, "-maxrate", rate, "-bufsize", rate,
            "-x264-params", "nal-hrd=cbr", "-pix_fmt", "yuv420p", str(root / f"{name}.mp4"),
        ], check=True, timeout=30)
    assert (root / "small.mp4").stat().st_size < 1024**2 < (root / "large.mp4").stat().st_size
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(root))) as server:
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", hits, root
        finally:
            server.shutdown()
            t.join(timeout=3)


@pytest.mark.integration
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="нужен ffmpeg")
@pytest.mark.parametrize("limit,quality,auto,expected,requests", [
    (50, 0, True, "large", 1),
    (1, 0, True, "small", 2),
    (50, 0, False, "large", 0),
    (50, 360, False, "small", 0),
])
def test_one_page_one_file(buttons, monkeypatch, tmp_path, limit, quality, auto, expected, requests):
    origin, hits, root = buttons
    hits.clear()
    # Исключение для единственного локального HTTP-сервера теста.
    monkeypatch.setattr(webpage, "is_public_url", lambda u: u.startswith(origin + "/"))
    result = Downloader(make_settings(tmp_path, max_upload_mb=limit)).fetch(
        url=f"{origin}/buttons.html", platform="generic", kind="video", quality=quality, auto_fit=auto,
        workdir=tmp_path / "out", on_progress=lambda _: None, cancel=threading.Event(),
    )
    assert result.path.read_bytes() == (root / f"{expected}.mp4").read_bytes()
    assert result.height == (720 if expected == "large" else 360)
    target = "/large.mp4?x=a%2Bb&v=1" if expected == "large" else "/small.mp4"
    assert [p for method, p in hits if method == "GET"] == ["/buttons.html", target]
    assert sum(method == "HEAD" for method, _ in hits) == requests
