"""Interactive setup, separate from the MCP protocol process."""

import asyncio
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from . import credentials, registration
from .credentials import Problem
from .profiles import Catalog
from .transport import ApiError, exchange

RUN = Path(__file__).resolve().parents[1] / "run.py"


async def handshake():
    # The handshake is deliberately offline; it never reads the operator's token.
    params = StdioServerParameters(command=sys.executable, args=["-IB", str(RUN)])
    async with (
        asyncio.timeout(25),
        stdio_client(params) as streams,
        ClientSession(*streams) as client,
    ):
        init = await client.initialize()
        tools = (await client.list_tools()).tools
        if init.serverInfo.name != "bschek-mcp" or not {
            "balance",
            "check_ip",
            "check_vless",
            "start_check",
        } <= {t.name for t in tools}:
            raise Problem("Не удалось проверить набор инструментов MCP.")
        return len(tools)


def check_key(value):
    try:
        account = exchange({"action": "account"}, value)
    except ApiError as ex:
        if ex.status in (401, 403):
            raise Problem(
                "Доступ отклонён. Проверьте токен и тариф BSChek (Bronze или выше)."
            ) from None
        raise
    if type(account.get("balance_total")) is not int:
        raise Problem("BSChek не вернул данные аккаунта. Токен не сохранён.")
    return account


def login(rotate=False):
    existing = credentials.saved()
    if not existing or rotate:
        value = credentials.hidden(
            "Вставьте токен BSChek из «Кабинет → API» и нажмите Enter. Ввод скрыт: "
        )
        check_key(value)
        credentials.store(value)
    else:
        check_key(existing)
    print("BSChek подтвердил доступ. Платных запросов не было.")


def add_profile():
    name = input("ID своего профиля (латиница, цифры, дефис, подчёркивание): ").strip()
    if not name:
        return
    c = Catalog()
    replace = name in c.data
    if replace and input("Обновить этот профиль? [y/N] ").strip().lower() not in ("y", "да"):
        return
    entry = credentials.hidden("Вставьте диагностическую ссылку VLESS или IP/домен. Ввод скрыт: ")
    try:
        if entry.startswith("vless://"):
            c.add(name, link=entry, replace=replace)
        else:
            c.add(name, host=entry, replace=replace)
    except (ValueError, TypeError):
        raise Problem(
            "Нужен корректный ID и одна VLESS-ссылка с UUID и портом либо публичный IPv4 или домен."
        ) from None
    print("Профиль сохранён локально.")


def run(action):
    if action == "profile":
        add_profile()
        return
    if action == "logout":
        credentials.remove()
        print("Токен удалён из системного хранилища.")
        return
    if action == "remove":
        registration.uninstall()
        print("MCP отключён. Токен и данные остались на компьютере.")
        return
    n = asyncio.run(handshake())
    print(f"MCP запущен через stdio. Инструментов доступно — {n}.", flush=True)
    if action == "check":
        print(
            "Проверена версия из архива. Ранее настроенное подключение Codex",
            "найдено." if registration.registered() else "не найдено.",
        )
        print("Локальная проверка завершена. Запросов к BSChek не было.")
        return
    if action not in ("setup", "update"):
        raise Problem("Неизвестный режим.")
    if action == "setup" and registration.registered() and sys.stdin.isatty():
        v = input(
            "Enter — обновить, 1 — свой профиль, 2 — заменить токен, 3 — отключить MCP, 4 — удалить токен: "
        ).strip()
        if v == "1":
            return add_profile()
        if v == "3":
            return run("remove")
        if v == "4":
            return run("logout")
        if v not in ("", "2"):
            raise Problem("Выберите пункт меню.")
        rotate = v == "2"
    else:
        rotate = False
    login(rotate)
    registration.install(Path(sys.executable), RUN)
    print("Готово. BSChek MCP подключён к Codex.")
    print("Откройте новый чат Codex и напишите «Покажи баланс BSChek».")
    if (
        action == "setup"
        and sys.stdin.isatty()
        and not Catalog().data
        and input("Добавить свой диагностический профиль сейчас? [y/N] ").strip().lower()
        in (
            "y",
            "да",
        )
    ):
        add_profile()


def main():
    os.umask(0o077)
    if os.name == "nt":
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    try:
        run(sys.argv[1])
    except Problem as ex:
        sys.exit(str(ex))
    except (EOFError, KeyboardInterrupt):
        sys.exit("Операция отменена.")
    except Exception:  # noqa: BLE001 - prevent secrets in setup tracebacks
        sys.exit("Операция не завершена. Проверьте хранилище паролей, сеть и настройки Codex.")
