"""Build the portable server in the user profile. This file needs only Python's stdlib."""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE))
from bschek import registration
from bschek.credentials import home


def files():
    for name in ("run.py", "pyproject.toml", "uv.lock"):
        yield SOURCE / name
    yield from sorted((SOURCE / "bschek").glob("*.py"))


def materialize():
    if type(os.environ.get("BSCHEK_UV")) is not str:
        raise ValueError("Запустите Install.command или Install.cmd.")
    uv = Path(os.environ["BSCHEK_UV"])
    if not uv.is_absolute() or not uv.is_file():
        raise ValueError("uv не найден.")
    root = home()
    stamp = hashlib.sha256()
    for f in files():
        if f.is_symlink():
            raise ValueError("Символическая ссылка в архиве.")
        stamp.update(f.name.encode())
        stamp.update(f.read_bytes())
    version = tomllib.loads((SOURCE / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    target = root / "releases" / (version + "-" + stamp.hexdigest()[:12])
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    (target / "bschek").mkdir(mode=0o700, exist_ok=True)
    if any(p.is_symlink() for p in (root, target.parent, target, target / "bschek")):
        raise ValueError("Не удалось проверить каталог установки.")
    for src in files():
        dest = target / src.relative_to(SOURCE)
        if dest.exists() and not dest.is_symlink() and dest.read_bytes() == src.read_bytes():
            continue
        if dest.is_symlink() or dest.exists():
            raise ValueError("Файлы установленной версии изменились. Проверьте каталог releases.")
        shutil.copyfile(src, dest)
    print("BSChek MCP", version, "· Подготовка окружения…", flush=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in (
            "VIRTUAL_ENV",
            "UV_PROJECT_ENVIRONMENT",
            "BSCHEK_API_TOKEN",
            "PYTHONPATH",
            "PYTHONHOME",
        )
    }
    subprocess.run(
        [
            str(uv),
            "sync",
            "--quiet",
            "--no-config",
            "--frozen",
            "--no-dev",
            "--python",
            sys._base_executable,
        ],
        check=True,
        cwd=target,
        env=env,
    )
    py = target / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not py.is_file():
        raise ValueError("Python для MCP не найден.")
    return py, target / "run.py"


def main():
    os.umask(0o077)
    if os.name == "nt":
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    for option in ("update", "uninstall", "check", "profile"):
        group.add_argument("--" + option, action="store_true")
    args = parser.parse_args()
    managed = registration.registered()
    if args.uninstall:
        print("Запись удалена из Codex." if registration.uninstall() else "Управляемой записи нет.")
        print("Хранилище паролей, история и файлы остались на компьютере.")
        return 0
    if args.profile and not managed:
        raise ValueError("Сначала запустите установщик без параметров.")
    py, script = materialize()
    action = (
        "check"
        if args.check
        else "profile"
        if args.profile
        else "update"
        if args.update
        else "setup"
    )
    proc = subprocess.run([str(py), "-IB", str(script), action], cwd=script.parent, check=False)
    return proc.returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("Установка остановлена.")
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as err:
        if isinstance(err, subprocess.CalledProcessError):
            sys.exit("Не удалось установить зависимости. Проверьте интернет и повторите запуск.")
        if isinstance(err, tomllib.TOMLDecodeError):
            sys.exit("Проверьте синтаксис config.toml. Запись MCP не изменена.")
        sys.exit(
            "Установка остановлена. Проверьте права на каталог и существующую запись bschek-mcp в config.toml."
        )
