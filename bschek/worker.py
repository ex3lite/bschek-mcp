"""BSChek API request mapping and response minimization."""

import json
import re
import urllib.error
import urllib.request
from uuid import UUID

BASE = "https://bsbord.com/v1/"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def route(q):
    action = q["action"]
    body = q.get("body")
    headers = {"Accept": "application/json"}
    if action in ("probe", "vless", "stop_probe"):
        headers["Idempotency-Key"] = str(UUID(q["idempotency"]))
    if action == "account":
        return "account", None, headers
    if action == "operators":
        mode = q["dpi"]
        if mode not in ("on", "off", "any"):
            raise ValueError
        return "operators?dpi=" + mode, None, headers
    if action in ("status", "cancel"):
        tid = int(q["test_id"])
        if tid <= 0:
            raise ValueError
        url = "vless/" + str(tid)
        return (url + "/cancel", {}, headers) if action == "cancel" else (url, None, headers)
    if action == "stop_probe":
        return "probe/cancel", {}, headers
    if action not in ("vless", "probe", "preview") or not isinstance(body, dict):
        raise ValueError
    mode = body["dpi"]
    if mode not in ("off", "on", "any") or not body["operators"]:
        raise ValueError
    for op in body["operators"]:
        bits = op.split("|")
        if (
            len(bits) != 3
            or "*" in op
            or bits[2] not in ("on", "off")
            or (mode != "any" and bits[2] != mode)
        ):
            raise ValueError
    keys = {"raw_input", "core"} if action == "vless" else {"targets", "probes", "sni_hosts"}
    if set(body) - keys - {"dpi", "operators"}:
        raise ValueError
    return "probe/preview" if action == "preview" else action, body, headers


def send(q, secret):
    path, body, headers = route(q)
    if not secret:
        raise ValueError
    headers["Authorization"] = "Bearer " + secret
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    opener = urllib.request.build_opener(NoRedirect)
    req = urllib.request.Request(BASE + path, data=data, headers=headers)
    try:
        with opener.open(req, timeout=85 if path == "probe" else 23) as r:
            d = json.loads(r.read(8 * 1024 * 1024))
    except urllib.error.HTTPError as e:
        code = "http_error"
        try:
            error = json.loads(e.read(16000)).get("error")
            raw = error.get("code") if isinstance(error, dict) else error
            if (
                isinstance(raw, str)
                and re.fullmatch("[a-z_0-9]{2,55}", raw)
                and not raw.startswith("bsk_")
            ):
                code = raw
        except (TypeError, ValueError, AttributeError, OSError):
            code = "http_error"
        wait = e.headers.get("Retry-After", "")
        return {
            "error": code,
            "status": e.code,
            "retry_after": int(wait) if wait.isdigit() else None,
        }
    if path == "account":
        d = {
            k: d.get(k)
            for k in (
                "tier",
                "balance_total",
                "bonus_credits",
                "balance_credits",
                "min_interval_sec",
                "tier_expires_at",
            )
        }
    elif path == "vless":
        d = {
            k: d.get(k)
            for k in (
                "outcome",
                "test_id",
                "cost_credits",
                "n_servers",
                "n_modems",
                "queue_pos",
                "skipped_unavailable",
                "skipped_dpi_off",
            )
        }
    elif path.startswith("vless/") and path.endswith("/cancel") or path == "probe/cancel":
        d = {
            k: d.get(k)
            for k in (
                "outcome",
                "state",
                "refund",
                "refunded",
                "stopped_jobs",
                "test_id",
                "cost_credits",
            )
        }
    elif path.startswith("vless/"):
        fields = [
            "ok",
            "protocol",
            "server_name",
            "server_addr",
            "operator",
            "operator_name",
            "region",
            "channel_state",
            "used_core",
            "tcp_ok",
            "tunnel_up",
            "tcp_latency_ms",
            "tsp_latency_ms",
            "sni_check_ok",
            "sni_cert_match",
            "sni_check_latency_ms",
            "speed_mbps",
            "fail_reason",
            "core_fallback",
            "core_fallback_tried",
        ]
        rows = []
        for item in d.get("result") or []:
            if not isinstance(item, dict):
                continue
            row = {k: item.get(k) for k in fields}
            row["targets"] = [
                {"ok": t.get("ok"), "target": str(t.get("target", "")).split("?")[0][:140]}
                for t in (item.get("targets") or [])
                if isinstance(t, dict)
            ]
            rows.append(row)
        d = {
            k: d.get(k)
            for k in (
                "test_id",
                "state",
                "queue_pos",
                "result_ready",
                "completed_at",
                "used_core",
                "core_requested",
            )
        }
        d["result"] = rows
    elif path == "probe":
        d = {
            k: d.get(k)
            for k in ("outcome", "cost_credits", "refunded", "n_targets", "by_target", "skipped")
        }
    raw = json.dumps(d, ensure_ascii=False)
    if re.search(r"(?i)[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", raw):
        return {"error": "unsafe_provider_response"}
    if secret in raw or re.search(r"(?i)(?:vless|vmess|trojan|ss|hysteria2)://|bsk_live_", raw):
        return {"error": "unsafe_provider_response"}
    return {"data": d}
