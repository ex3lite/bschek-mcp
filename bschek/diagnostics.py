"""Summarize failures and suggest narrow follow-up plans without buying a test."""

from collections import Counter, defaultdict

from .report import filter_rows


def diagnose(rows):
    full = filter_rows(rows, "any", status="ok")
    partial = filter_rows(rows, "any", status="partial")
    failed = filter_rows(rows, "any", status="failed")
    outcomes = Counter(
        t.get("ok") for x in rows for t in x.get("targets", []) if type(t.get("ok")) is bool
    )
    reasons = Counter(x.get("fail_reason") or "unspecified" for x in partial + failed)
    sites = Counter(
        t.get("target") or "unknown"
        for x in rows
        for t in x.get("targets", [])
        if t.get("ok") is False
    )
    return {
        "pairs": len(rows),
        "full": len(full),
        "partial": len(partial),
        "failed": len(failed),
        "unknown": len(rows) - len(full) - len(partial) - len(failed),
        "targets_ok": outcomes[True],
        "targets_failed": outcomes[False],
        "reasons": dict(reasons.most_common(24)),
        "failed_sites": dict(sites.most_common(24)),
        "by_mode": dict(Counter(x.get("channel_state") or "unknown" for x in rows)),
    }


def retry_groups(rows, catalog):
    names = defaultdict(list)
    for name, p in catalog.items():
        if p["vless"]:
            names[f"{p['host']}:{p['port']}"].append(name)
    issues = filter_rows(rows, "any", status="failed") + filter_rows(rows, "any", status="partial")
    # Never generate the rectangular product of unrelated failing pairs.
    by_profile = defaultdict(set)
    skipped = 0
    for x in issues:
        candidates = names.get(x.get("server_addr"), [])
        mode = {"DPI_OFF": "off", "DPI_ON": "on"}.get(x.get("channel_state"))
        region = x.get("region")
        op = x.get("operator")
        if len(candidates) != 1 or not region or not op or not mode:
            skipped += 1
            continue
        key = f"{op}|{region}|{mode}".casefold()
        by_profile[(candidates[0], mode)].add(key)
    groups = defaultdict(list)
    for (name, mode), keys in sorted(by_profile.items()):
        groups[(mode, tuple(sorted(keys)))].append(name)
    plans = [
        {"profiles": ids, "dpi": mode, "operators": list(keys)}
        for (mode, keys), ids in groups.items()
    ]
    return {
        "issue_rows": len(issues),
        "skipped_ambiguous_or_unknown": skipped,
        "suggested_pairs": sum(len(g["operators"]) * len(g["profiles"]) for g in plans),
        "check_vless_arguments": plans,
        "submitted": False,
    }
