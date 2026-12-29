"""Запуск уже настроенного общего шлюза. Не устанавливает службу и не меняет доступ."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .config import PROJECT_ROOT, read_dotenv
from .runtime import hermes_has_receiver


def _cli(exe: Path, *args: str):
    try:
        result = subprocess.run(
            [str(exe), *args, "--json"], capture_output=True, stdin=subprocess.DEVNULL,
            timeout=85, check=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise RuntimeError("Hermes не ответил. Проверьте соединение и статус шлюза.") from None


def _matches(home: Path, project: Path) -> bool:
    target = home / "plugins" / "mediagrab_links" / "project.txt"
    try:
        path = Path(target.read_text("utf-8-sig").strip())
        return path.is_absolute() and path.resolve() == project.resolve()
    except (OSError, ValueError, RuntimeError):
        return False


def _connected(home: Path, token: str) -> bool:
    try:
        state = json.loads((home / "gateway_state.json").read_text("utf-8"))
        telegram = state["platforms"]["telegram"]
        return (
            state["gateway_state"] == "running" and telegram["state"] == "connected"
            and not telegram.get("needs_attention")
            and telegram.get("writer_pid", state["pid"]) == state["pid"]
            and isinstance(state["pid"], int)
            and hermes_has_receiver(token, expected_pid=state["pid"])
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def ensure(home: Path, project: Path, exe: Path, token: str, *, wait: float = 15) -> None:
    if not _matches(home, project):
        raise RuntimeError("В этом профиле Hermes не настроен модуль для данной папки MediaGrab.")
    if not token or token != os.environ.get("TELEGRAM_BOT_TOKEN"):
        raise RuntimeError("Проверьте, что у MediaGrab и Hermes настроен один Telegram-бот.")
    plugins = _cli(exe, "plugins", "list", "--enabled", "--no-bundled")
    if not isinstance(plugins, list) or not any(
        isinstance(item, dict) and item.get("name") == "mediagrab_links"
        and item.get("status") == "enabled" and item.get("source") == "user"
        for item in plugins
    ):
        raise RuntimeError("Пользовательский модуль mediagrab_links не включён в Hermes.")
    status = _cli(exe, "gateway", "ensure", "--no-replace", "--timeout", "60")
    if not isinstance(status, dict) or status.get("state") != "ready":
        raise RuntimeError("Шлюз Hermes пока не готов. Другие процессы не остановлены.")
    deadline = time.monotonic() + wait
    while not _connected(home, token):
        if time.monotonic() >= deadline:
            raise RuntimeError("Hermes запущен, но подключение к нужному Telegram-боту не подтверждено.")
        time.sleep(0.5)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if os.name != "nt":
        print("Этот способ запуска предназначен для Windows.")
        return 1
    default = Path(os.environ["LOCALAPPDATA"]) / "hermes"
    home = Path(os.getenv("HERMES_HOME") or default)
    # Модуль в Hermes запускает отдельный процесс с настройками из файла.
    # Не подменяем их значениями из родительской оболочки и не передаём их CLI.
    values = read_dotenv(PROJECT_ROOT / ".env")
    token = values.get("BOT_TOKEN", "").strip() or values.get("TELEGRAM_BOT_TOKEN", "").strip()
    print("Проверяю подключение Hermes и MediaGrab…", flush=True)
    try:
        ensure(home, PROJECT_ROOT, default / "bin" / "hermes.exe", token)
    except RuntimeError as exc:
        print(exc)
        return 1
    print("Шлюз подключён к Telegram. Отправьте боту одну ссылку в личном чате.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
