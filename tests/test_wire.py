import json
from uuid import uuid4

import pytest

from bschek import worker


def send(q):
    return worker.send(q, "MOCK-TOKEN")


class Reply:
    def __init__(self, data):
        self.data = data

    def read(self, _):
        return json.dumps(self.data).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


class Opener:
    def __init__(self):
        self.sent = []

    def open(self, req, timeout):
        self.sent.append(req)
        if req.full_url.endswith("/account"):
            return Reply({"tier": "test", "balance_total": 5000, "webhook_secret": "DO-NOT-RETURN"})
        return Reply(
            {
                "test_id": 21,
                "state": "done",
                "cost_credits": 123,
                "configs": [{"link": "vless://DO-NOT-RETURN"}],
                "result": [],
            }
        )


@pytest.fixture
def wire(monkeypatch):
    obj = Opener()
    monkeypatch.setattr(worker.urllib.request, "build_opener", lambda *a: obj)
    return obj


def test_account(wire):
    d = send({"action": "account"})
    assert d["data"]["balance_total"] == 5000
    assert "secret" not in str(d)
    assert "MOCK-TOKEN" not in str(d)


def test_submission_and_replay(wire):
    data = {
        "action": "vless",
        "body": {
            "raw_input": "vless://DO-NOT-RETURN",
            "operators": ["mts|цфо|off"],
            "dpi": "off",
            "core": "",
        },
        "idempotency": str(uuid4()),
    }
    for _ in range(2):
        r = send(data)
        assert r["data"]["test_id"] == 21 and "DO-NOT-RETURN" not in str(r)
    first, last = wire.sent
    assert (
        first.headers["Idempotency-key"] == last.headers["Idempotency-key"] == data["idempotency"]
    )
    assert first.full_url == "https://bsbord.com/v1/vless"
    assert first.data == last.data and json.loads(first.data)["dpi"] == "off"
    assert first.headers["Authorization"] == "Bearer MOCK-TOKEN"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"action": "http"},
        {"action": "vless", "body": {}, "idempotency": str(uuid4())},
        {"action": "preview", "body": {"dpi": "off", "operators": ["mts|цфо|on"]}},
        {"action": "preview", "body": {"dpi": "off", "operators": []}},
        {
            "action": "preview",
            "body": {"dpi": "off", "operators": ["mts|цфо|off"], "webhook_url": "example.org"},
        },
    ],
)
def test_bad_calls_blocked(wire, kwargs):
    with pytest.raises((ValueError, KeyError)):
        send(kwargs)
    assert not wire.sent
