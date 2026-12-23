from bschek.diagnostics import diagnose, retry_groups


def test_non_cartesian():
    rows = [
        {
            "channel_state": "DPI_OFF",
            "region": "ЦФО",
            "server_addr": "a.example.com:443",
            "operator": "mts",
            "ok": True,
            "fail_reason": "targets_partial",
            "targets": [
                {"target": "example.com", "ok": False},
                {"target": "example.org", "ok": True},
            ],
        },
        {
            "channel_state": "DPI_OFF",
            "region": "ЮФО",
            "server_addr": "b.example.com:443",
            "operator": "tele2",
            "ok": False,
        },
        {
            "channel_state": "DPI_OFF",
            "region": "ЮФО",
            "server_addr": "c.example.com:443",
            "operator": "tele2",
            "ok": True,
        },
        {
            "channel_state": "DPI_ON",
            "region": "ЦФО",
            "server_addr": "unknown.example.com:443",
            "operator": "mts",
            "ok": False,
        },
    ]
    catalog = {k: {"host": k + ".example.com", "port": 443, "vless": True} for k in "abc"}
    r = retry_groups(rows, catalog)
    assert r["suggested_pairs"] == 2
    assert r["skipped_ambiguous_or_unknown"] == 1
    assert r["check_vless_arguments"] == [
        {"profiles": ["a"], "operators": ["mts|цфо|off"], "dpi": "off"},
        {"profiles": ["b"], "operators": ["tele2|юфо|off"], "dpi": "off"},
    ]
    d = diagnose(rows)
    assert d["partial"] == 1 and d["failed"] == 2 and d["full"] == 1
    assert d["failed_sites"] == {"example.com": 1}


def test_skip_ambiguous():
    catalog = {k: {"host": "same.example.com", "port": 443, "vless": True} for k in "ab"}
    r = retry_groups(
        [
            {
                "ok": False,
                "server_addr": "same.example.com:443",
                "channel_state": "DPI_OFF",
                "region": "ЦФО",
                "operator": "mts",
            }
        ],
        catalog,
    )
    assert r["suggested_pairs"] == 0 and r["skipped_ambiguous_or_unknown"] == 1
