"""Bounded summaries and paired comparisons for flat BSChek VLESS results."""

import math
import re
from collections import Counter, defaultdict
from statistics import median

_MODES = {"DPI_OFF": "off", "DPI_ON": "on"}
_RANK = {"failed": 0, "partial": 1, "ok": 2}
_GROUP_LIMIT = 40
_SAMPLE_LIMIT = 20
_UNKNOWN = {"", "-", "n/a", "none", "null", "unknown", "неизвестно"}
_SECRET = re.compile(r"://|[@?#=\x00-\x1f]|[a-zA-Z0-9_-]{32,}")
type Key = tuple[str, str, str, str]


def _label(value: object) -> str:
    """Never interpolate configs, URLs or long opaque identifiers into reports."""
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if len(value) > 96 or value.casefold() in _UNKNOWN or _SECRET.search(value):
        return ""
    return value


def _mode(row: dict) -> str:
    return _MODES.get(str(row.get("channel_state")).strip().upper(), "unknown")


def _status(row: dict) -> str:
    if row.get("fail_reason") == "targets_partial":
        return "partial"
    targets = row.get("targets")
    if isinstance(targets, list):
        outcomes = {t["ok"] for t in targets if isinstance(t, dict) and type(t.get("ok")) is bool}
        if len(outcomes) == 2:
            return "partial"
    if type(row.get("ok")) is not bool:
        return "unknown"
    return "ok" if row["ok"] else "failed"


def filter_rows(
    rows: list[dict],
    dpi: str = "off",
    operator: str = "",
    region: str = "",
    status: str = "all",
) -> list[dict]:
    """Filter original rows, using actual channel state even for mixed runs."""
    if dpi not in ("off", "on", "any"):
        raise ValueError("dpi must be off, on or any")
    if status != "all" and status not in _RANK:
        raise ValueError("status must be all, ok, partial or failed")
    operator, region = operator.strip().casefold(), region.strip().casefold()
    return [
        row
        for row in rows
        if (dpi == "any" or _mode(row) == dpi)
        and (not operator or _label(row.get("operator")).casefold() == operator)
        and (not region or _label(row.get("region")).casefold() == region)
        and (status == "all" or _status(row) == status)
    ]


def _key(row: dict) -> Key:
    return (
        _label(row.get("server_name")),
        _label(row.get("operator")).casefold(),
        _label(row.get("region")).casefold(),
        _mode(row),
    )


def _counts(statuses: Counter) -> dict:
    return {"total": statuses.total(), **{s: statuses[s] for s in (*_RANK, "unknown")}}


def _metric(rows: list[dict], field: str) -> dict:
    values = [
        value
        for row in rows
        if type(value := row.get(field)) in (int, float)
        and 0 <= value < 1e15
        and math.isfinite(value)
    ]
    return {"samples": len(values), "median": round(median(values), 2) if values else None}


def summarize(rows: list[dict]) -> dict:
    """Count all supplied rows. The caller chooses the filter before summarizing."""
    groups = {name: defaultdict(Counter) for name in ("by_profile", "by_operator", "by_mode")}
    totals = Counter()
    successes = []
    for row in rows:
        profile, operator, _, mode = _key(row)
        status = _status(row)
        totals[status] += 1
        if status == "ok":
            successes.append(row)
        groups["by_profile"][profile or "unknown"][status] += 1
        groups["by_operator"][operator or "unknown"][status] += 1
        groups["by_mode"][mode][status] += 1

    report = _counts(totals)
    report["ok_tcp_latency_ms"] = _metric(successes, "tcp_latency_ms")
    report["ok_speed_mbps"] = _metric(successes, "speed_mbps")
    for group, buckets in groups.items():
        labels = sorted(buckets, key=lambda label: (-buckets[label].total(), label))
        report[group] = {label: _counts(buckets[label]) for label in labels[:_GROUP_LIMIT]}
        report[group + "_omitted"] = max(0, len(labels) - _GROUP_LIMIT)
    return report


def _index(rows: list[dict]) -> tuple[dict[Key, list[dict]], int]:
    indexed = defaultdict(list)
    unknown = 0
    for row in rows:
        key = _key(row)
        if not all(key) or key[-1] == "unknown":
            unknown += 1
        else:
            indexed[key].append(row)
    return indexed, unknown


def _identity(key: Key) -> dict:
    return dict(zip(("server_name", "operator", "region", "dpi"), key, strict=True))


def _address(row: dict) -> str | None:
    address = _label(row.get("server_addr"))
    if address and re.fullmatch(r"[\w.\[\]:-]+", address):
        return address
    return None


def compare(rows_before: list[dict], rows_after: list[dict]) -> dict:
    """Pair unique keys only. Address changes are independent of status changes."""
    before, unknown_before = _index(rows_before)
    after, unknown_after = _index(rows_after)
    counts = Counter()
    samples = []
    conflicts = []
    for key in sorted(before.keys() | after.keys()):
        left, right = before.get(key, []), after.get(key, [])
        if len(left) > 1 or len(right) > 1:
            counts["duplicate_keys"] += 1
            counts["excluded_duplicates_before"] += len(left)
            counts["excluded_duplicates_after"] += len(right)
            if len(conflicts) < _SAMPLE_LIMIT:
                conflicts.append({**_identity(key), "before": len(left), "after": len(right)})
            continue
        if not left or not right:
            counts["only_before" if left else "only_after"] += 1
            continue

        counts["matched"] += 1
        old, new = _status(left[0]), _status(right[0])
        if "unknown" in (old, new):
            outcome = "unknown_status"
        elif old == new:
            outcome = "unchanged"
        else:
            outcome = "improved" if _RANK[new] > _RANK[old] else "regressed"
        counts[outcome] += 1

        addr_before, addr_after = _address(left[0]), _address(right[0])
        changed = addr_before is not None and addr_after is not None and addr_before != addr_after
        if not addr_before or not addr_after:
            counts["unknown_address"] += 1
        if changed:
            counts["address_changes"] += 1
        if outcome != "unchanged" or changed:
            counts["changes"] += 1
            if len(samples) < _SAMPLE_LIMIT:
                samples.append(
                    {
                        **_identity(key),
                        "before": old,
                        "after": new,
                        "outcome": outcome,
                        "address_before": addr_before,
                        "address_after": addr_after,
                    }
                )

    fields = (
        "matched",
        "improved",
        "regressed",
        "unchanged",
        "unknown_status",
        "address_changes",
        "unknown_address",
        "only_before",
        "only_after",
        "duplicate_keys",
        "excluded_duplicates_before",
        "excluded_duplicates_after",
    )
    return {
        **{field: counts[field] for field in fields},
        "unknown_before": unknown_before,
        "unknown_after": unknown_after,
        "changes": samples,
        "changes_omitted": counts["changes"] - len(samples),
        "duplicates": conflicts,
        "duplicates_omitted": counts["duplicate_keys"] - len(conflicts),
    }
