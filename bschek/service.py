"""Limited owner diagnostics with exact operator selection and a durable payment boundary."""

import copy
import csv
import json
import re
import time
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.parse import urlsplit

from . import report
from .ledger import TTL, Ledger
from .profiles import STATE, Catalog, directory, fingerprint, settings
from .transport import ApiError, Problem, request

DEFAULT = ["mts", "beeline", "megafon", "tele2"]
REGIONS = ("цфо", "юфо", "пфо", "сфо", "уфо", "дфо", "kgd", "крым")


_finished = OrderedDict()
_cache_lock = Lock()
_CACHE_TTL = 300


def _get_result(api, test_id):
    # Per-process, bounded cache. Never retain credentials or a mutable remote job.
    if api is not request:
        return api("status", test_id=test_id)
    with _cache_lock:
        cached = _finished.get(test_id)
        if cached and time.monotonic() < cached[0]:
            _finished.move_to_end(test_id)
            return copy.deepcopy(cached[1])
    d = api("status", test_id=test_id)
    if (
        d.get("state") == "done"
        and d.get("result_ready")
        and d.get("test_id") == test_id
        and len(d.get("result") or []) <= 500
    ):
        with _cache_lock:
            _finished[test_id] = (time.monotonic() + _CACHE_TTL, copy.deepcopy(d))
            while len(_finished) > 8:
                _finished.popitem(last=False)
    return d


def stamp(t):
    return datetime.fromtimestamp(t, UTC).isoformat()


def points(api, dpi):
    data = api("operators", dpi=dpi)
    if isinstance(data, dict):
        data = data.get("operators", data.get("units", []))
    result = {}
    for o in data:
        key = o.get("op_key", "")
        if not re.fullmatch(r"[\w.-]{1,48}\|[\w.-]{1,24}\|(on|off)", key):
            continue
        op, reg, m = key.split("|")
        if (
            dpi not in (m, "any")
            or o.get("channel_state") != "DPI_" + m.upper()
            or o.get("dpi") != m
        ):
            continue
        result[key] = {
            "key": key,
            "operator": op,
            "region": reg,
            "dpi": m,
            "available": o.get("probeable") is True,
        }
    return list(result.values())


def select(units, dpi, operators, regions):
    ops = list(dict.fromkeys(x.strip().casefold() for x in operators))
    regs = {s.strip().casefold() for s in regions}
    if not ops or ("*" in ops and len(ops) > 1):
        raise Problem("Specify operators, or * alone for all points.")
    live = [u for u in units if u["available"] and (not regs or u["region"] in regs)]
    chosen = []
    for op in ops:
        candidates = [u for u in live if op in ("*", u["operator"], u["key"])]
        if not candidates:
            raise Problem("No matching live point. Check operators, regions and dpi.")
        if regs or op == "*" or "|" in op:
            chosen += candidates
        else:
            for m in ("off", "on"):
                slots = [u for u in candidates if u["dpi"] == m]
                if not slots:
                    continue
                chosen.append(
                    min(
                        slots,
                        key=lambda x: (
                            REGIONS.index(x["region"]) if x["region"] in REGIONS else 100,
                            x["key"],
                        ),
                    )
                )
    if regs - {p["region"] for p in chosen}:
        raise Problem("Some requested regions have no available point.")
    if dpi == "any" and {p["dpi"] for p in chosen} != {"on", "off"}:
        raise Problem("Both modes must be available for any. Choose on or off for one mode.")
    keys = sorted({u["key"] for u in chosen})
    if not keys:
        raise Problem("Empty selection.")
    return keys


def compact_probe(d):
    rows = []
    for addr, item in (d.get("by_target") or {}).items():
        for key, z in (item.get("by_operator") or {}).items():
            parts = key.split("|")
            tcp = z.get("tcp") or {}
            icmp = z.get("icmp") or {}
            rows.append(
                {
                    "server_name": addr,
                    "server_addr": item.get("target_resolved"),
                    "operator": z.get("operator") or parts[0],
                    "region": z.get("region") or (parts[1] if len(parts) == 3 else None),
                    "channel_state": z.get("channel_state"),
                    "ok": z.get("ok"),
                    "dns_fail": z.get("dns_fail"),
                    "tcp_ok": tcp.get("ok"),
                    "tcp_latency_ms": tcp.get("latency_ms"),
                    "loss_pct": icmp.get("loss_pct"),
                    "rtt_ms": icmp.get("rtt_avg_ms"),
                    "sni_ok": [t.get("ok") for t in (z.get("sni") or []) if isinstance(t, dict)],
                }
            )
    return {
        "outcome": d.get("outcome"),
        "refunded": d.get("refunded"),
        "rows": rows,
        "skipped": len(d.get("skipped") or []),
    }


def view(r):
    s = json.loads(r["spec"])
    result = json.loads(r["result"] or "{}")
    return dict(
        plan_id=r["id"],
        state=r["state"],
        kind=r["kind"],
        created=stamp(r["created"]),
        profiles=s["profiles"],
        dpi=s["dpi"],
        points=s["operators"],
        pairs=r["pairs"],
        reserved_credits=r["reserve"],
        cost_credits=r["cost"],
        test_id=result.get("test_id"),
        **({"expires": stamp(r["created"] + TTL)} if r["state"] == "planned" else {}),
    )


class Service:
    def __init__(self, api=request, catalog=None, ledger=None, limits=None):
        self.api = api
        self.catalog = catalog or Catalog()
        self.db = ledger or Ledger()
        self.limits = limits or settings()

    def budget(self):
        return {
            "limits": self.limits,
            "rolling_24h": self.db.usage(),
            "unit": "1 credit = 0.01 RUB",
            "scope": "This MCP only. VLESS reservation is an estimate, not a provider price cap.",
        }

    def account(self):
        d = self.api("account")
        return {
            k: d.get(k)
            for k in (
                "tier",
                "balance_total",
                "balance_credits",
                "bonus_credits",
                "tier_expires_at",
                "min_interval_sec",
            )
        }

    def payload(self, kind, s):
        names = s["profiles"]
        body = {"dpi": s["dpi"], "operators": s["operators"]}
        if kind == "vless":
            links = [self.catalog.link(n) for n in names]
            if len({l.partition("#")[0] for l in links}) != len(links):
                raise Problem("Duplicate VLESS profiles.")
            body.update(raw_input="\n".join(links), core="" if s["core"] == "auto" else s["core"])
        elif kind == "probe":
            reg = [self.catalog.resolve(n) for n in names]
            targets = [x["ip"] if s["use_ip"] and x.get("ip") else x["host"] for x in reg]
            if s["use_ip"] and any(
                not x.get("ip") and not re.fullmatch("[0-9.]+", x["host"]) for x in reg
            ):
                raise Problem("No pinned IP for this profile. Choose use_ip=false.")
            targets = [
                h if x["port"] == 443 else h + ":" + str(x["port"]) for h, x in zip(targets, reg)
            ]
            if len(set(targets)) != len(names):
                raise Problem("Duplicate endpoints.")
            body.update(
                targets=targets, probes={k: k in s["probes"] for k in ("tcp", "icmp", "sni")}
            )
            if "sni" in s["probes"]:
                if len(names) != 1 or re.fullmatch("[0-9.]+", reg[0]["host"]):
                    raise Problem("SNI needs one registered hostname.")
                body["sni_hosts"] = [reg[0]["host"]]
        else:
            raise Problem("Unknown check type.")
        return body

    @staticmethod
    def digest(kind, body):
        return fingerprint(kind + json.dumps(body, sort_keys=True))

    def quote(self, body):
        q = self.api("preview", body=body)
        if (
            set(q["selected_units"]) != set(body["operators"])
            or q["n_targets"] != len(body["targets"])
            or type(q["cost_credits"]) is not int
            or q["cost_credits"] < 0
        ):
            raise Problem("Quote scope differs from the requested check.")
        return q["cost_credits"]

    def prepare(self, kind, profiles, operators, dpi="off", regions=(), **extra):
        names = sorted({n.lstrip("#") for n in profiles})
        if not names or len(names) != len(profiles):
            raise Problem("Use unique registered profile IDs.")
        for n in names:
            self.catalog.resolve(n)
        keys = select(points(self.api, dpi), dpi, operators, regions)
        pairs = len(keys) * len(names)
        if pairs > self.limits["max_pairs"]:
            raise Problem("Too many pairs. Reduce profiles or operator points.")
        spec = dict(profiles=names, dpi=dpi, operators=keys, **extra)
        body = self.payload(kind, spec)
        reserve = (
            self.quote(body) if kind == "probe" else pairs * self.limits["vless_reserve_per_pair"]
        )
        if reserve > self.limits["max_order_credits"]:
            raise Problem("Order exceeds the local credit limit.")
        r = self.db.plan(kind, self.digest(kind, body), spec, pairs, reserve)
        return view(r) | {
            "price": "provider preview"
            if kind == "probe"
            else "estimate only; VLESS has no guaranteed price cap",
            "targets": body.get("targets") or [self.catalog.resolve(n)["host"] for n in names],
            "options": extra,
            "submitted_now": False,
        }

    def start(self, plan_id, confirm_pairs, confirm_credits):
        r = self.db.get(plan_id)
        if r["state"] in ("submitted", "cancelled"):
            return view(r) | {"reused": True}
        kind = r["kind"]
        body = self.payload(kind, json.loads(r["spec"]))
        if self.digest(kind, body) != r["digest"]:
            raise Problem("Plan changed. Prepare it again.")
        if (r["pairs"], r["reserve"]) != (confirm_pairs, confirm_credits):
            raise Problem("Confirm exact pairs and reserved credits.")
        if r["state"] == "planned":
            if time.time() - r["created"] >= TTL:
                raise Problem("Expired plan.")
            if kind == "probe" and self.quote(body) != r["reserve"]:
                raise Problem("Provider quote changed. No charge.")
            if self.account()["balance_total"] < r["reserve"]:
                raise Problem("Insufficient credits for the local reservation.")
        if not self.db.claim(plan_id, self.limits, confirm_pairs, confirm_credits):
            return view(self.db.get(plan_id)) | {"reused": True}
        try:
            d = self.api(kind, body=body, idempotency=plan_id)
            cost = d["cost_credits"]
            if type(cost) != int or cost < 0:
                raise ValueError
            if kind == "vless":
                if type(d["test_id"]) is not int or d["test_id"] < 1:
                    raise ValueError
                ans = {
                    k: d.get(k)
                    for k in ("test_id", "n_modems", "n_servers", "queue_pos", "outcome")
                }
                ans["skipped_points"] = len(d.get("skipped_unavailable") or []) + len(
                    d.get("skipped_dpi_off") or []
                )
            else:
                ans = compact_probe(d)
            self.db.finish(plan_id, "submitted", ans, cost)
        except Exception as e:
            rejected = (
                isinstance(e, ApiError)
                and e.status in {400, 401, 402, 403, 422, 429}
                and r["state"] == "planned"
            )
            self.db.finish(plan_id, "rejected" if rejected else "uncertain")
            if rejected:
                raise
            raise Problem(
                "Unconfirmed submission. Check history and reuse only this plan ID within 23h."
            ) from None
        return (
            view(self.db.get(plan_id))
            | {k: v for k, v in ans.items() if k != "rows"}
            | {"over_reserve": cost > r["reserve"], "reused": False}
        )

    def cancel(self, plan_id):
        r = self.db.get(plan_id)
        if r["state"] == "planned":
            self.db.stop(plan_id, "planned")
        elif r["kind"] == "vless" and r["state"] == "submitted":
            tid = json.loads(r["result"])["test_id"]
            s = self.api("status", test_id=tid)
            if s.get("state") not in ("queued", "running"):
                raise Problem("Not an active VLESS check.")
            self.api("cancel", test_id=tid)
            self.db.stop(plan_id, "submitted")
        elif r["kind"] == "probe" and r["state"] in ("sending", "uncertain"):
            if time.time() - r["started"] > 23 * 3600:
                raise Problem("Expired cancellation window.")
            d = self.api("stop_probe", idempotency=plan_id)
            return {
                "stop_requested": True,
                "stopped_jobs": d.get("stopped_jobs"),
                "reconcile": "The original probe response determines the actual cost.",
            }
        elif r["state"] != "cancelled":
            raise Problem("Not cancellable. Inspect history.")
        return view(self.db.get(plan_id))

    def fetch(self, test_id):
        d = _get_result(self.api, test_id)
        if d["test_id"] != test_id:
            raise Problem("Mismatched test ID.")
        rows = d.get("result") or []
        names = {v["tag"]: k for k, v in getattr(self.catalog, "data", {}).items() if v.get("tag")}
        for z in rows:
            if z.get("server_name") in names:
                z["server_name"] = names[z["server_name"]]
            if z.get("speed_mbps") == 0:
                z["speed_mbps"] = None
            for key in ("server_name", "server_addr"):
                v = z.get(key)
                if (
                    v
                    and not re.fullmatch(r"[\w .:\[\]()-]{1,150}", str(v))
                    or v
                    and re.search(r"(?i)[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", str(v))
                ):
                    z[key] = ""
            for t in z.get("targets") or []:
                t["target"] = urlsplit(t.get("target") or "").hostname or ""
        return (
            {
                k: d.get(k)
                for k in (
                    "test_id",
                    "state",
                    "completed_at",
                    "queue_pos",
                    "result_ready",
                    "used_core",
                    "core_requested",
                )
            },
            rows,
        )

    def results(
        self,
        test_id,
        dpi="off",
        operator="",
        region="",
        status="all",
        offset=0,
        limit=0,
        export=False,
    ):
        meta, rows = self.fetch(test_id)
        if not meta["result_ready"]:
            return meta
        rows = report.filter_rows(rows, dpi, operator, region, status)
        out = meta | {"dpi": dpi, "summary": report.summarize(rows)}
        if limit:
            out.update(
                rows=rows[offset : offset + limit],
                next_offset=offset + limit if len(rows) > offset + limit else None,
            )
        if export:
            out["file"] = export_csv(test_id, rows)
        return out

    def compare(self, before, after, dpi="off"):
        a, r1 = self.fetch(before)
        b, r2 = self.fetch(after)
        if not (a["result_ready"] and b["result_ready"]):
            raise Problem("Both checks must be finished.")
        return {
            "before": a,
            "after": b,
            "dpi": dpi,
            "comparison": report.compare(report.filter_rows(r1, dpi), report.filter_rows(r2, dpi)),
        }

    def probe_results(self, plan_id, dpi="off"):
        r = self.db.get(plan_id)
        if r["kind"] != "probe" or not r["result"]:
            raise Problem("No completed IP check for this plan.")
        d = json.loads(r["result"])
        rows = report.filter_rows(d["rows"], dpi)
        return view(r) | {
            "filter": dpi,
            "rows": rows,
            "summary": report.summarize(rows),
            "refunded": d.get("refunded"),
            "skipped": d.get("skipped"),
        }


def export_csv(test_id, rows):
    cols = [
        "server_name",
        "server_addr",
        "operator",
        "region",
        "channel_state",
        "ok",
        "fail_reason",
        "tcp_ok",
        "tcp_latency_ms",
        "used_core",
        "speed_mbps",
    ]
    with NamedTemporaryFile(
        mode="w",
        encoding="utf-8-sig",
        newline="",
        prefix=f"bschek-{test_id}-",
        suffix=".csv",
        dir=directory(STATE / "exports"),
        delete=False,
    ) as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(cols + ["failed_targets"])
        for x in rows:
            values = [x.get(k) for k in cols] + [
                ",".join(t["target"] for t in x.get("targets", []) if not t.get("ok"))
            ]
            writer.writerow(
                [
                    "'" + v
                    if isinstance(v, str) and v.lstrip().startswith(("=", "@", "+", "-"))
                    else v
                    for v in values
                ]
            )
    return "~/" + Path(f.name).relative_to(Path.home()).as_posix()
