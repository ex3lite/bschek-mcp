"""No external calls. Only synthetic identifiers and an in-memory password vault."""

import asyncio
import json
import sys
import tomllib
from uuid import uuid4

import pytest

from bschek import credentials, profiles, registration, setup, transport, worker
from bschek.credentials import Problem


class Vault:
    def __init__(self):
        self.items = {}

    def set_password(self, service, name, value):
        self.items[service, name] = value

    def get_password(self, service, name):
        return self.items.get((service, name))

    def delete_password(self, service, name):
        self.items.pop((service, name), None)


@pytest.fixture
def local(tmp_path, monkeypatch):
    vault = Vault()
    monkeypatch.setattr(credentials, "vault", lambda: vault)
    monkeypatch.setattr(profiles, "keychain", lambda: vault)
    monkeypatch.setattr(profiles, "CONFIG", tmp_path / "settings")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    return vault


def test_install_without_leaking(tmp_path, local, monkeypatch, capsys):
    sentinel = "bsk_" + "live_" + uuid4().hex
    monkeypatch.setattr(credentials, "hidden", lambda _: sentinel)
    sent = []

    def fake(q, secret):
        assert secret == sentinel
        sent.append(q)
        return {"data": {"balance_total": 1, "tier": "test"}}

    monkeypatch.setattr(worker, "send", fake)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    setup.run("setup")
    assert sent == [{"action": "account"}]
    config = (tmp_path / "codex" / "config.toml").read_text(encoding="utf-8")
    assert "bschek-mcp" in tomllib.loads(config)["mcp_servers"]
    assert sentinel not in config and sentinel not in str(capsys.readouterr())
    assert credentials.token() == sentinel
    setup.run("logout")
    assert not local.items
    assert registration.uninstall()


def test_no_overwrite_on_rejected_token(monkeypatch, local):
    sentinel = "bsk_" + "live_" + uuid4().hex
    credentials.store(sentinel)
    monkeypatch.setattr(credentials, "hidden", lambda _: "bsk_" + "live_" + uuid4().hex)
    monkeypatch.setattr(worker, "send", lambda *a: {"error": "unauthorized", "status": 401})
    with pytest.raises(Problem):
        setup.login(rotate=True)
    assert credentials.token() == sentinel


def test_no_network_without_token(local, monkeypatch):
    monkeypatch.setattr(worker, "send", lambda *a: pytest.fail("unexpected network"))
    with pytest.raises(Problem):
        transport.request("account")


def test_only_opaque_labels_leave_machine(local, tmp_path):
    uid = str(uuid4())
    link = "vless://" + uid + "@west.example.org:443#sensitive-label"
    c = profiles.Catalog()
    c.add("local-name", link=link)
    raw = c.link("local-name")
    assert "local-name" not in raw and "sensitive-label" not in raw
    assert uid not in json.dumps(c.show()) and uid not in c.path.read_text()
    assert c.link("local-name") == profiles.Catalog().link("local-name")


def test_handshake_without_credentials():
    assert asyncio.run(setup.handshake()) == 16


def test_no_fallback_to_echo(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(Problem):
        credentials.hidden("token")


def test_no_redirect():
    assert (
        worker.NoRedirect().redirect_request(None, None, 302, "", None, "https://other.example.org")
        is None
    )


def test_provider_echo_suppressed(monkeypatch):
    uid = str(uuid4())

    class Fake:
        def open(self, *a, **kw):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, n):
            return json.dumps({"result": [{"fail_reason": uid}]}).encode()

    monkeypatch.setattr(worker.urllib.request, "build_opener", lambda *args: Fake())
    response = worker.send({"action": "status", "test_id": 101}, "dummy-marker")
    assert response == {"error": "unsafe_provider_response"}
