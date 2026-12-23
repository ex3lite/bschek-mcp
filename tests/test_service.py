import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from bschek import profiles, server, worker
from bschek.ledger import Ledger
from bschek.service import DEFAULT, Service, points, select
from bschek.transport import ApiError, Problem

MARKER = "private-marker-never-export"


class Catalog:
    secret = MARKER

    def resolve(self, name):
        if name not in ("10", "20"):
            raise Problem("Unknown")
        return {"host": name + ".example.com", "ip": f"192.0.2.{name}", "port": 443}

    def link(self, name):
        return "vless://" + self.secret + "@" + self.resolve(name)["host"] + ":443#" + name


class API:
    def __init__(self):
        self.billed = {}
        self.calls = []
        self.quote = 30
        self.timeout = False
        self.gate = None
        self.wait = threading.Event()

    def __call__(self, a, **kw):
        self.calls.append((a, kw))
        if a == "account":
            return {"balance_total": 5000, "webhook_secret": MARKER}
        if a == "operators":
            return [
                {
                    "op_key": op + "|" + reg + "|" + m,
                    "dpi": m,
                    "channel_state": "DPI_" + m.upper(),
                    "probeable": True,
                }
                for m in ["off", "on"]
                for op in DEFAULT
                for reg in ["пфо", "цфо"]
            ]
        if a == "preview":
            return {
                "cost_credits": self.quote,
                "selected_units": kw["body"]["operators"],
                "n_targets": len(kw["body"]["targets"]),
            }
        if a == "status":
            return {"state": "running", "test_id": 21}
        if a == "cancel":
            return {"outcome": "cancelled"}
        assert a in ("probe", "vless")
        p = kw["idempotency"]
        self.billed.setdefault(p, kw["body"])
        assert self.billed[p] == kw["body"]
        if self.timeout:
            self.timeout = False
            raise TimeoutError(MARKER)
        if self.gate:
            self.wait.set()
            assert self.gate.wait(5)
        if a == "probe":
            return {
                "cost_credits": 30,
                "by_target": {
                    "192.0.2.10": {
                        "by_operator": {
                            "mts|цфо|off": {
                                "channel_state": "DPI_OFF",
                                "tcp": {"ok": True},
                                "ok": True,
                            }
                        }
                    }
                },
            }
        return {
            "cost_credits": 103,
            "test_id": 21,
            "outcome": "queued",
            "n_modems": 1,
            "n_servers": 1,
        }


@pytest.fixture
def s(tmp_path):
    return Service(API(), Catalog(), Ledger(tmp_path), profiles.DEFAULTS.copy())


def make(s, ids=("10",), dpi="off"):
    return s.prepare("vless", ids, ["mts"], dpi=dpi, core="auto")


def start(s, p):
    return s.start(p["plan_id"], p["pairs"], p["reserved_credits"])


@pytest.mark.parametrize(("mode", "num"), [("off", 4), ("on", 4), ("any", 8)])
def test_scope(s, mode, num):
    plan = server.check_vless(s, ["#10"], dpi=mode)
    assert plan["pairs"] == num
    assert {k.split("|")[-1] for k in plan["points"]} == (
        {"on", "off"} if mode == "any" else {mode}
    )
    start(s, plan)
    body = next(iter(s.api.billed.values()))
    assert body["dpi"] == mode and body["operators"] == plan["points"]
    assert (
        worker.route({"action": "vless", "body": body, "idempotency": plan["plan_id"]})[0]
        == "vless"
    )


def test_filters(s):
    d = points(s.api, "off")
    assert len(d) == 8
    assert len(select(d, "off", ["*"], [])) == 8
    assert select(d, "off", ["mts"], ["ПФО"]) == ["mts|пфо|off"]
    assert select(d, "off", ["mts|пфо|off"], []) == ["mts|пфо|off"]
    for sel in ([], ["bad"], ["mts|пфо|on"]):
        with pytest.raises(Problem):
            select(d, "off", sel, [])
    for mode in ("off", "on"):
        with pytest.raises(ValueError):
            worker.route({"action": "preview", "body": {"dpi": mode, "operators": ["mts|цфо|any"]}})


def test_default_and_replay(s, tmp_path):
    p = server.check_vless(s, ["10"])
    assert p["dpi"] == "off"
    assert p == server.check_vless(s, ["10"])
    assert not s.api.billed
    assert not start(s, p)["reused"]
    new = Service(s.api, s.catalog, Ledger(tmp_path), s.limits)
    assert start(new, p)["reused"]
    assert server.check_vless(new, ["10"])["state"] == "submitted"
    assert len(s.api.billed) == 1
    assert MARKER.encode() not in s.db.db.read_bytes()
    assert MARKER not in json.dumps(s.account())


def test_indeterminate(s, tmp_path):
    p = make(s)
    s.api.timeout = True
    with pytest.raises(Problem, match="Unconfirmed"):
        start(s, p)
    assert s.db.usage() == {"outstanding": 1, "pairs": 1, "committed_credits": 150}
    old = make(s)
    assert p["plan_id"] == old["plan_id"]
    reply = start(Service(s.api, s.catalog, Ledger(tmp_path), s.limits), old)
    assert reply["test_id"] == 21 and len(s.api.billed) == 1
    assert s.db.usage()["committed_credits"] == 103


def test_concurrent(s, tmp_path):
    p = make(s)
    s.api.gate = threading.Event()
    with ThreadPoolExecutor(2) as pool:
        tid = pool.submit(start, s, p)
        assert s.api.wait.wait(3)
        try:
            with pytest.raises(Problem, match="progress"):
                start(Service(s.api, s.catalog, Ledger(tmp_path), s.limits), p)
        finally:
            s.api.gate.set()
        assert tid.result()["test_id"] == 21
    assert sum(a == "vless" for a, _ in s.api.calls) == 1


def test_change(s):
    p = make(s)
    with pytest.raises(Problem):
        s.start(p["plan_id"], 2, 150)
    s.catalog.secret = "different"
    with pytest.raises(Problem, match="changed"):
        start(s, p)
    assert not s.api.billed


def test_budget(s):
    s.limits["daily_pairs"] = 1
    p = make(s)
    start(s, p)
    with pytest.raises(Problem):
        start(s, make(s, ["20"]))
    assert len(s.api.billed) == 1
    s.limits["daily_pairs"] = 100
    s.limits["daily_credits"] = 200
    with pytest.raises(Problem):
        start(s, make(s, ["20"]))
    assert len(s.api.billed) == 1


def test_ip(s):
    p = server.check_ip(s, ["10"], operators=["mts"], probes=["sni", "tcp"])
    assert p["reserved_credits"] == 30
    assert not s.api.billed
    s.api.quote = 31
    with pytest.raises(Problem, match="quote changed"):
        start(s, p)
    s.api.quote = 30
    start(s, p)
    assert s.probe_results(p["plan_id"])["rows"][0]["tcp_ok"]
    assert s.probe_results(p["plan_id"], "on")["rows"] == []
    with pytest.raises(Problem):
        server.check_ip(s, ["10", "20"], probes=["sni"])


def test_cancellation(s):
    p = make(s)
    assert s.cancel(p["plan_id"])["state"] == "cancelled"
    assert start(s, p)["state"] == "cancelled"
    assert not s.api.billed
    p = make(s)
    start(s, p)
    assert s.cancel(p["plan_id"])["state"] == "cancelled"
    assert s.db.usage()["committed_credits"] == 103


def test_failsafe(s, monkeypatch):
    monkeypatch.setattr(server, "Service", lambda: s)
    for name, args in [
        ("check_vless", {"profiles": ["10"], "dpi": "foo"}),
        ("check_ip", {"profiles": ["10"], "operators": []}),
        ("start_check", {"plan_id": "junk"}),
        ("balance", {"token": MARKER}),
        ("check_ip", {"profiles": ["8.8.8.8"]}),
    ]:
        ret = asyncio.run(server.call_tool(name, args))
        assert ret.isError and MARKER not in str(ret)
    assert not s.api.calls


def test_expiry(s, monkeypatch):
    p = make(s)
    with s.db.tx() as conn:
        conn.execute("UPDATE checks SET created=1")
    with pytest.raises(Problem, match="Expired"):
        start(s, p)
    assert not s.api.billed
    s.api.timeout = True
    p = make(s)
    with pytest.raises(Problem):
        start(s, p)
    with s.db.tx() as conn:
        conn.execute("UPDATE checks SET started=1")
    with pytest.raises(Problem, match="replay"):
        start(s, p)


def test_rejected(s):
    p = make(s)
    api = s.api

    def reject(a, **kw):
        if a == "vless":
            raise ApiError(400, "invalid_request")
        return api(a, **kw)

    s.api = reject
    with pytest.raises(ApiError):
        start(s, p)
    assert s.db.usage()["pairs"] == 0


def test_bad_profiles():
    for value in (
        "localhost",
        "192.168.0.1",
        "example.org:443",
        "2001:db8::1",
        "name.local",
        "0.0.0.0",
        "example.org\nfoo",
    ):
        with pytest.raises(Problem):
            profiles.hostname(value)
    with pytest.raises(ValueError):
        profiles.validate("vless://invalid@host.example.com:443")


def test_finished_cache(monkeypatch):
    from bschek import service

    calls = []

    def api(action, test_id):
        assert action == "status"
        calls.append(test_id)
        return {
            "test_id": test_id,
            "state": "done" if test_id == 101 else "running",
            "result_ready": test_id == 101,
            "result": [{"ok": True}],
        }

    monkeypatch.setattr(service, "request", api)
    service._finished.clear()
    d = service._get_result(api, 101)
    d["result"][0]["ok"] = False
    assert service._get_result(api, 101)["result"][0]["ok"]
    for _ in range(2):
        service._get_result(api, 102)
    assert calls == [101, 102, 102]
    service._finished.clear()


def test_requote_can_create_new_plan(s):
    p = server.check_ip(s, ["10"])
    s.api.quote = 42
    q = server.check_ip(s, ["10"])
    assert p["plan_id"] != q["plan_id"] and q["reserved_credits"] == 42
    with pytest.raises(Problem):
        start(s, p)
