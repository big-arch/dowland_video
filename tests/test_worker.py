from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time

import pytest

from mediagrab.config import Settings
from mediagrab.errors import DownloadCancelled, DownloadFailed
from mediagrab.network import AddressGuard
from mediagrab.worker import ProcessDownloader, _HIDDEN, _messages


@pytest.mark.parametrize("address", ["127.0.0.1", "169.254.169.254", "10.1.1.1", "::1", "198.18.0.10"])
def test_private_redirect_and_dns_answers_are_blocked(address, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda name, port: [(2, 1, 6, "", (address, port))])
    guard = AddressGuard(False)
    with pytest.raises(OSError):
        guard.resolve("cdn.example.org", 443)
    with pytest.raises(OSError):
        guard.audit("socket.connect", (None, (address, 443)))


def test_vpn_mapping_only_for_public_names(monkeypatch):
    ip = "198.18.1.132"
    monkeypatch.setattr(socket, "getaddrinfo", lambda name, port: [(2, 1, 6, "", (ip, port))])
    guard = AddressGuard(True)
    with pytest.raises(OSError):
        guard.resolve(ip, 443)
    assert guard.resolve("example.org", 443)[0][-1] == (ip, 443)
    guard.audit("socket.connect", (None, (ip, 443)))
    with pytest.raises(OSError):
        guard.resolve("localhost", 8080)
    with pytest.raises(OSError):
        guard.audit("socket.connect", (None, ("127.0.0.1", 443)))


@pytest.mark.parametrize("cancelled", [True, False])
def test_process_reaped_when_cancelled_or_stalled(cancelled):
    event = threading.Event()
    if cancelled:
        event.set()
    with subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(20)"],
        stdout=subprocess.PIPE, start_new_session=os.name != "nt", creationflags=_HIDDEN,
    ) as proc:
        started = time.monotonic()
        with pytest.raises(DownloadCancelled if cancelled else DownloadFailed):
            list(_messages(proc, event, idle=0.1))
        assert proc.poll() is not None
        assert time.monotonic() - started < 7


def test_process_rechecks_url_before_opening(tmp_path):
    settings = Settings.from_env()
    worker = ProcessDownloader(settings)
    with pytest.raises(DownloadFailed, match="публичная"):
        worker.fetch(url="http://127.0.0.1:12345/a.mp4", platform="generic", workdir=tmp_path,
                     quality=0, kind="video", on_progress=lambda _: None, cancel=threading.Event())
