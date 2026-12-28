"""Одна загрузка в отдельном процессе с отменой и контролем простоя."""
from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict, replace
from pathlib import Path

from .config import Settings
from .downloader import Downloader, MediaResult, Progress, ProgressCallback
from .errors import DownloadCancelled, DownloadFailed, FileTooLarge
from .links import GENERIC, detect_platform, is_public_url
from .network import AddressGuard

_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_CRASH = "Загрузчик завершился без файла. Попробуйте другую ссылку."
_STALLED = "Сайт перестал передавать данные. Загрузка остановлена. Можно повторить попытку."


def _stop(proc: subprocess.Popen) -> None:
    """Останавливаем исключительно поддерево запущенного нами загрузчика."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            taskkill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
            subprocess.run([str(taskkill), "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=4, creationflags=_HIDDEN)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, KeyError, subprocess.SubprocessError):
        pass
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


def _messages(proc: subprocess.Popen, cancel: threading.Event, *, idle: float):
    """Блокирующий readline вынесен в поток для совместимости с Windows pipes."""
    events = queue.Queue()

    def read():
        try:
            for line in proc.stdout:
                events.put(line)
        finally:
            events.put(None)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    started = time.monotonic()
    deadline = started + idle
    previous = None
    try:
        while True:
            if cancel.is_set():
                raise DownloadCancelled()
            now = time.monotonic()
            if now >= deadline or now - started >= 3600:
                raise DownloadFailed(_STALLED)
            try:
                line = events.get(timeout=0.2)
            except queue.Empty:
                continue
            if line is None:
                break
            event = json.loads(line)
            if "progress" in event:
                progress = event["progress"]
                key = (progress["stage"], progress["downloaded"])
                if key != previous:
                    deadline = time.monotonic() + (max(120, idle) if key[0] == "processing" else idle)
                    previous = key
            yield event
    finally:
        if proc.poll() is None and not cancel.is_set():
            try:
                proc.wait(timeout=0.35)
            except subprocess.TimeoutExpired:
                pass
        _stop(proc)
        reader.join(timeout=1)


class ProcessDownloader(Downloader):
    def fetch(self, *, url: str, platform: str, kind: str, quality: int, workdir: Path,
              on_progress: ProgressCallback, cancel: threading.Event, auto_fit: bool = False) -> MediaResult:
        if cancel.is_set():
            raise DownloadCancelled()
        settings = self.settings
        # Ни адрес, ни ключи доступа не должны появляться в командной строке.
        payload = {
            "job": dict(url=url, platform=platform, kind=kind, quality=quality,
                        workdir=str(workdir.resolve()), auto_fit=auto_fit),
            "settings": dict(cookies_dir=str(settings.cookies_dir.resolve()),
                             max_upload_mb=settings.max_upload_mb, ffmpeg_path=self.ffmpeg,
                             proxy=settings.proxy if platform != GENERIC else None,
                             request_timeout=settings.request_timeout, js_runtime=settings.js_runtime,
                             allow_fake_ip_dns=settings.allow_fake_ip_dns, threads_enabled=settings.threads_enabled),
        }
        allowed = {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP", "TMPDIR",
                   "USERPROFILE", "LOCALAPPDATA", "APPDATA", "LANG", "HOME", "LC_ALL", "LD_LIBRARY_PATH",
                   "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"}
        env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe":
            exe = exe.with_name("python.exe")
        with subprocess.Popen(
            [str(exe), "-B", "-m", "mediagrab.worker"], env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=_HIDDEN, start_new_session=os.name != "nt",
        ) as proc:
            try:
                proc.stdin.write(json.dumps(payload).encode())
                proc.stdin.close()
            except OSError:
                _stop(proc)
                raise DownloadFailed(_CRASH) from None
            events = _messages(proc, cancel, idle=max(40, settings.request_timeout * 3))
            try:
                for event in events:
                    if "progress" in event:
                        on_progress(Progress(**event["progress"]))
                    elif "large" in event:
                        raise FileTooLarge(*event["large"])
                    elif "error" in event:
                        raise DownloadFailed(event["error"])
                    elif "result" in event:
                        fields = event["result"]
                        path = Path(fields["path"]).resolve()
                        if (not path.is_relative_to(workdir.resolve()) or not path.is_file()
                                or path.stat().st_size != fields["size"]):
                            raise DownloadFailed(_CRASH)
                        fields.update(path=path, thumbnail=None)
                        return MediaResult(**fields)
            finally:
                events.close()
        raise DownloadFailed(_CRASH)


def main() -> None:
    def emit(**event):
        sys.stdout.buffer.write(json.dumps(event, default=str).encode() + b"\n")
        sys.stdout.buffer.flush()

    last = 0
    stage = ""

    def report(progress: Progress):
        nonlocal last, stage
        now = time.monotonic()
        if progress.stage != stage or now - last >= 0.7:
            last, stage = now, progress.stage
            progress.title = progress.title[:100]
            emit(progress=asdict(progress))

    try:
        data = json.load(sys.stdin.buffer)
        job = data["job"]
        if not is_public_url(job["url"]) or job["platform"] != (detect_platform(job["url"]) or GENERIC):
            raise DownloadFailed("Нужна публичная веб-ссылка на видео.")
        job["workdir"] = Path(job["workdir"])
        data["settings"]["cookies_dir"] = Path(data["settings"]["cookies_dir"])
        settings = replace(Settings.from_env(), **data["settings"])
        AddressGuard(settings.allow_fake_ip_dns, settings.proxy).install()
        result = Downloader(settings).fetch(**job, cancel=threading.Event(), on_progress=report)
        emit(result=asdict(result))
    except FileTooLarge as exc:
        emit(large=[exc.size, exc.limit])
    except DownloadFailed as exc:
        emit(error=exc.user_message)
    except Exception:
        emit(error=_CRASH)


if __name__ == "__main__":
    main()
