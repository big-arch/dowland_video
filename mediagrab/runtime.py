"""Один процесс на каталог данных. Блокировка освобождается системой и при сбое."""
from __future__ import annotations

import hashlib
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path


def hermes_has_receiver(token: str, *, expected_pid: int | None = None) -> bool:
    """Не запускаем второй getUpdates поверх Hermes с тем же токеном.

    Только наблюдение. Чужую блокировку не снимаем, настройки не меняем.
    """
    if not token:
        return False
    base = Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    folder = Path(os.getenv("HERMES_GATEWAY_LOCK_DIR") or base / "hermes" / "gateway-locks")
    key = hashlib.sha256(token.encode()).hexdigest()[:16]
    try:
        lease = json.loads((folder / f"telegram-bot-token-{key}.lock").read_text(encoding="utf-8"))
        pid = int(lease["pid"])
        if pid <= 0 or pid > 2**31 - 1 or (expected_pid is not None and pid != expected_pid):
            return False
        if sys.platform == "win32":
            # os.kill(pid, 0) в Windows не является безопасной проверкой процесса.
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            handle = kernel.OpenProcess(0x00100000, False, pid)
            if not handle:
                return False
            try:
                return kernel.WaitForSingleObject(handle, 0) == 258
            finally:
                kernel.CloseHandle(handle)
        os.kill(pid, 0)
        return True
    except (OSError, KeyError, ValueError, TypeError, OverflowError):
        return False


@contextmanager
def instance_lock(directory: Path):
    with (directory / "mediagrab.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        except PermissionError:
            # Windows возвращает EACCES, когда этот байт уже заблокирован.
            if os.name != "nt":
                raise
            yield False
        else:
            yield True
