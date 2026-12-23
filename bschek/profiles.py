"""Local-only profile management. A tool call cannot write the inventory."""

import hashlib
import ipaddress
import json
import os
import re
import tempfile
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from .credentials import Problem, home, vault

CONFIG = home() / "settings"
STATE = home() / "state"
SERVICE = "bschek-mcp.portable.vless.v1"
LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,28}")
DEFAULTS = {
    "max_pairs": 100,
    "daily_pairs": 300,
    "max_order_credits": 15000,
    "daily_credits": 30000,
    "vless_reserve_per_pair": 150,
}


def directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    s = path.stat()
    if path.is_symlink() or (os.name != "nt" and (s.st_mode & 0o077 or s.st_uid != os.getuid())):
        raise Problem("Use a private user-only directory (0700).")
    return path


def settings():
    file = directory(CONFIG) / "limits.json"
    d = json.loads(file.read_text()) if file.exists() else {}
    if (
        not isinstance(d, dict)
        or set(d) - set(DEFAULTS)
        or any(type(v) != int or not 1 <= v <= 100000000 for v in d.values())
    ):
        raise Problem("Invalid limits.json")
    return DEFAULTS | d


def hostname(h):
    if not isinstance(h, str) or len(h) > 253:
        raise Problem("Invalid target.")
    try:
        addr = ipaddress.ip_address(h)
    except ValueError:
        if (
            "." not in h
            or not re.fullmatch(r"[a-zA-Z]{2,63}", h.split(".")[-1])
            or not all(
                re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", s)
                for s in h.split(".")
            )
            or h.lower().endswith(
                (".internal", ".localhost", ".local", ".home", ".invalid", ".test")
            )
        ):
            raise Problem("Use a public hostname or IPv4 address.")
    else:
        if addr.version != 4 or not addr.is_global or addr.is_multicast:
            raise Problem("Public IPv4 required.")
    return h.lower()


def validate(link):
    if not isinstance(link, str) or len(link) > 8192 or re.search(r"[\s\x00-\x1f\x7f]", link):
        raise ValueError
    parsed = urlsplit(link)
    if (
        parsed.scheme != "vless"
        or parsed.password is not None
        or not parsed.port
        or not parsed.username
    ):
        raise ValueError
    UUID(parsed.username)
    return hostname(parsed.hostname), parsed.port


def keychain():
    return vault()


def fingerprint(s):
    return hashlib.sha256(s.encode()).hexdigest()


class Catalog:
    def __init__(self):
        self.path = directory(CONFIG) / "profiles.json"
        self.data = json.loads(self.path.read_text()) if self.path.is_file() else {}

    def show(self):
        return {
            k: {field: v.get(field) for field in ("host", "port", "ip", "role")}
            | {"vless": bool(v.get("ref"))}
            for k, v in sorted(self.data.items())
        }

    def resolve(self, name):
        if name not in self.data:
            raise Problem("Unknown profile. Use profiles to see the registered IDs.")
        return self.data[name]

    def link(self, name):
        ref = self.resolve(name).get("ref")
        if not ref:
            raise Problem("No VLESS profile for that target.")
        try:
            s = keychain().get_password(SERVICE, ref)
            if (
                not s
                or fingerprint(s) != ref
                or validate(s) != (self.data[name]["host"], self.data[name]["port"])
            ):
                raise ValueError
        except Exception:  # noqa: BLE001 - prevent exception payloads crossing the secret boundary
            raise Problem(
                "Profile changed or the system credential store is unavailable."
            ) from None
        return s

    def add(self, name, *, link=None, host=None, port=443, ip=None, role="custom", replace=False):
        if not LABEL.fullmatch(name) or not re.fullmatch("[a-z-]{1,28}", role):
            raise ValueError
        tag = self.data.get(name, {}).get("tag") or "p-" + uuid4().hex[:16]
        if link:
            link = link.strip().partition("#")[0] + "#" + tag
            host, port = validate(link)
        if not host or not 1 <= port <= 65535:
            raise ValueError
        if ip and (not ipaddress.IPv4Address(ip).is_global or hostname(ip) != ip):
            raise ValueError
        d = {
            "host": hostname(host),
            "port": port,
            "ip": ip,
            "role": role,
            "tag": tag,
            "ref": fingerprint(link) if link else None,
        }
        if name in self.data and self.data[name] != d and not replace:
            raise Problem("Profile already exists. Use --replace for a deliberate rotation.")
        if link:
            k = keychain()
            if k.get_password(SERVICE, d["ref"]) != link:
                k.set_password(SERVICE, d["ref"], link)
            if k.get_password(SERVICE, d["ref"]) != link:
                raise Problem("Keychain verification failed.")
        self.data[name] = d
        with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as f:
            json.dump(self.data, f, indent=2, sort_keys=True)
        os.replace(f.name, self.path)
