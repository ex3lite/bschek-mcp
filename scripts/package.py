"""Build a reproducible ZIP exclusively from allowlisted files in a Git commit."""

import argparse
import hashlib
import subprocess
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
NAME = "bschek-mcp"
FILES = (
    "Install.command",
    "Install.cmd",
    "README.md",
    "bootstrap.py",
    "run.py",
    "pyproject.toml",
    "uv.lock",
)
MODULES = (
    "__init__",
    "credentials",
    "diagnostics",
    "ledger",
    "profiles",
    "registration",
    "report",
    "server",
    "service",
    "setup",
    "transport",
    "worker",
)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def build(out):
    sha = git("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    out.mkdir(exist_ok=True, parents=True)
    artifact = out / (NAME + ".zip")
    names = sorted([*FILES, *(f"bschek/{m}.py" for m in MODULES)])
    content = {}
    for f in names:
        mode = git("ls-tree", sha, "--", f).split(b" ", 1)[0]
        if mode not in (b"100644", b"100755"):
            raise ValueError(f)
        blob = git("show", f"{sha}:{f}")
        if f.endswith(".cmd"):
            blob = blob.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        content[NAME + "/" + f] = blob
    with ZipFile(artifact, "w") as z:
        for name, data in content.items():
            entry = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = (0o100755 if name.endswith(".command") else 0o100644) << 16
            z.writestr(entry, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    with ZipFile(artifact) as z:
        if z.namelist() != list(content) or any(z.read(k) != v for k, v in content.items()):
            raise ValueError("ZIP verification failed")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    (out / "SHA256SUMS").write_text(f"{digest}  {artifact.name}\n", encoding="ascii")
    print(sha, digest, len(content))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, default=ROOT / "dist")
    build(p.parse_args().out)
