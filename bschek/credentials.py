"""Credentials stay in an explicit OS vault. No plaintext fallback."""

import os
import re
import sys
import warnings
from getpass import GetPassWarning, getpass
from pathlib import Path

SERVICE = "bschek-mcp.portable.api.v1"
ACCOUNT = "bsbord.com"


class Problem(Exception):
    """Safe message suitable for an MCP client."""


def home():
    base = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" else Path.home() / ".local/share"
    return base / "bschek-mcp"


def vault():
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring

        return Keyring()
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring

        return WinVaultKeyring()
    if sys.platform.startswith("linux"):
        from keyring.backends.SecretService import Keyring

        return Keyring()
    raise Problem("Use macOS, Windows or a Linux desktop with Secret Service.")


def hidden(prompt):
    if not sys.stdin.isatty():
        raise Problem("Для скрытого ввода откройте установщик в интерактивном терминале.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        return getpass(prompt).strip()


def valid_token(value):
    if not isinstance(value, str) or not re.fullmatch(r"bsk_live_[A-Za-z0-9._~-]{8,500}", value):
        raise Problem("Нужен API-ключ BSChek формата bsk_live_… из раздела «Кабинет → API».")
    return value


def saved():
    try:
        return vault().get_password(SERVICE, ACCOUNT)
    except Exception:  # noqa: BLE001 - prevent keyring exception data from crossing MCP
        raise Problem(
            "Разблокируйте системное хранилище паролей. Для Linux нужен Secret Service."
        ) from None


def token():
    value = saved()
    if not value:
        raise Problem("Нет API-ключа. Запустите установщик и введите токен.")
    return valid_token(value)


def store(value):
    valid_token(value)
    try:
        k = vault()
        k.set_password(SERVICE, ACCOUNT, value)
        if k.get_password(SERVICE, ACCOUNT) != value:
            raise ValueError
    except Exception:  # noqa: BLE001 - keep secrets out of the error
        raise Problem("Не удалось сохранить токен в системном хранилище.") from None


def remove():
    if saved():
        vault().delete_password(SERVICE, ACCOUNT)
