"""Optional Hermes hook. The gateway remains the only Telegram update receiver."""
from __future__ import annotations

import atexit
import json
import os
import re
import subprocess
import threading
from pathlib import Path

_LOCK = threading.Lock()
_child = None
_REQUEST = re.compile(r"(?:(видео|максимум|mp3)\s+)?(https?://[^\s<>]+)", re.I)


def _project() -> Path:
    path = Path(__file__).with_name("project.txt").read_text(encoding="utf-8-sig").strip()
    root = Path(path)
    if not root.is_absolute() or not (root / "mediagrab" / "bridge.py").is_file():
        raise ValueError("MediaGrab project is not configured")
    return root


def _close():
    global _child
    if _child is not None and _child.stdin:
        try:
            _child.stdin.close()
        except OSError:
            pass
    _child = None


def _submit(request):
    global _child
    with _LOCK:
        if _child is None or _child.poll() is not None:
            _close()
            root = _project()
            exe = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            allowed = {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP",
                       "TMPDIR", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "LANG", "HOME",
                       "LC_ALL", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "LD_LIBRARY_PATH"}
            env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
            _child = subprocess.Popen(
                [str(exe), "-B", "-m", "mediagrab.bridge"], cwd=root,
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env=env,
            )
        try:
            _child.stdin.write(json.dumps(request).encode() + b"\n")
            _child.stdin.flush()
        except OSError:
            _close()
            raise


def consume(*, platform, source, message_id, text, **kwargs):
    """Only standalone URLs in authorized, non-topic private chats are forwarded."""
    if platform != "telegram" or source.get("chat_type") != "dm" or source.get("thread_id"):
        return None
    uid = str(source.get("user_id") or "")
    if not uid.isdecimal() or uid != str(source.get("chat_id")) or not str(message_id).isdecimal():
        return None
    match = _REQUEST.fullmatch((text or "").strip())
    if not match:
        return None
    mode = (match[1] or "видео").lower()
    bot_id = os.environ.get("TELEGRAM_BOT_TOKEN", "").partition(":")[0]
    if not bot_id.isdecimal():
        return {"action": "handled", "reply": "MediaGrab не смог проверить, какой бот подключён к Hermes."}
    try:
        _submit(dict(bot_id=bot_id, uid=uid, message_id=str(message_id), mode=mode, url=match[2]))
    except (OSError, ValueError):
        return {"action": "handled", "reply": "MediaGrab не запустился. Проверьте путь к проекту и окружение."}
    return {"action": "handled"}


def register(ctx):
    ctx.register_hook("post_gateway_admission", consume)
    atexit.register(_close)
