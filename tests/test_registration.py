import os
import stat
import tomllib
from pathlib import Path

import pytest

from bschek import registration


@pytest.fixture(autouse=True)
def config(tmp_path, monkeypatch):
    home = tmp_path / "Codex Профиль"
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return home / "config.toml"


def test_default_home(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEX_HOME")
    path = tmp_path / ".codex" / "config.toml"
    assert not registration.registered()
    assert not registration.uninstall()
    assert not path.parent.exists()
    assert registration.install(Path("python"), Path("run.py")) == path
    settings = tomllib.loads(path.read_text())["mcp_servers"]["bschek-mcp"]
    assert settings == {
        "command": str(Path("python").absolute()),
        "args": ["-IB", str(Path("run.py").absolute())],
        "startup_timeout_sec": 20,
        "tool_timeout_sec": 210,
    }


@pytest.mark.parametrize("ending", [b"", b"\n", b"\n\n", b"\r\n"])
def test_round_trip(config, tmp_path, ending):
    config.parent.mkdir()
    original = b'# comment\r\n[mcp_servers.other]\r\ncommand = "keep" # custom' + ending
    config.write_bytes(original)
    if os.name == "posix":
        config.chmod(0o644)
    python = tmp_path / "Путь 🦜" / ".venv" / "python"
    run = tmp_path / 'dir "a"' / "run.py"
    assert registration.install(python, run) == config
    assert registration.registered()
    installed = config.read_bytes()
    assert installed.startswith(original)
    settings = tomllib.loads(installed.decode())["mcp_servers"]["bschek-mcp"]
    assert settings["command"] == str(python)
    assert settings["args"] == ["-IB", str(run)]
    if os.name == "posix":
        assert stat.S_IMODE(config.stat().st_mode) == 0o600
    registration.install(python, run)
    assert config.read_bytes() == installed
    assert registration.uninstall()
    assert config.read_bytes() == original
    assert not registration.registered()
    assert not registration.uninstall()


def test_update_preserves_later_tables_and_windows_paths(config):
    registration.install(Path("python"), Path("run.py"))
    suffix = b'# untouched\n[projects."abc"]\ntrust_level = "trusted"\n'
    config.write_bytes(config.read_bytes() + suffix)
    python = Path(r"C:\Program Files\Мой MCP\python.exe")
    run = Path(r"C:\Program Files\Мой MCP\run.py")
    registration.install(python, run)
    servers = tomllib.loads(config.read_text(encoding="utf-8"))["mcp_servers"]
    assert servers["bschek-mcp"]["command"] == str(python)
    assert servers["bschek-mcp"]["args"] == ["-IB", str(run)]
    assert registration.uninstall()
    assert config.read_bytes() == suffix


@pytest.mark.parametrize(
    "original",
    [
        b"invalid = [",
        b'[mcp_servers."bschek-mcp"]\ncommand="mine"\n',
        b'mcp_servers = { bschek-mcp = { command = "mine" } }\n',
        b"# BEGIN bschek-mcp\n",
        b"# END bschek-mcp\n",
        b"# END bschek-mcp\n# BEGIN bschek-mcp\n",
        b"# BEGIN bschek-mcp\n# BEGIN bschek-mcp\n# END bschek-mcp\n",
        b"# BEGIN bschek-mcp\n[projects]\n# END bschek-mcp\n",
    ],
)
def test_refuse_foreign_or_malformed(config, original):
    config.parent.mkdir()
    config.write_bytes(original)
    with pytest.raises(ValueError):
        registration.install(Path("python"), Path("run.py"))
    with pytest.raises(ValueError):
        registration.uninstall()
    assert config.read_bytes() == original


def test_refuse_extra_settings(config):
    registration.install(Path("python"), Path("run.py"))
    edited = config.read_bytes() + b"enabled = false\n"
    config.write_bytes(edited)
    with pytest.raises(ValueError):
        registration.uninstall()
    assert config.read_bytes() == edited


def test_concurrent_edit(config, monkeypatch):
    config.parent.mkdir()
    config.write_bytes(b"# original")
    monkeypatch.setattr(os, "fsync", lambda fd: config.write_bytes(b"# edited"))
    with pytest.raises(RuntimeError, match="Concurrent"):
        registration.install(Path("python"), Path("run.py"))
    assert config.read_bytes() == b"# edited"
    assert list(config.parent.iterdir()) == [config]


def test_replace_failure(config, monkeypatch):
    def fail(source, target):
        raise PermissionError

    registration.install(Path("python"), Path("run.py"))
    original = config.read_bytes()
    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(PermissionError):
        registration.uninstall()
    assert config.read_bytes() == original
    assert list(config.parent.iterdir()) == [config]
