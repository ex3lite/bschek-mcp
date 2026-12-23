import json

import pytest

from bschek.report import compare, filter_rows, summarize


def row(**overrides):
    return {
        "server_name": "office",
        "server_addr": "one.example.org:443",
        "operator": "mts",
        "region": "ЦФО",
        "channel_state": "DPI_OFF",
        "ok": True,
        **overrides,
    }


def test_default_filter_is_observed_dpi_off():
    off = row()
    on = row(channel_state="DPI_ON")
    unknown = row(channel_state=None)
    rows = [off, on, unknown]
    assert filter_rows(rows) == [off]
    assert filter_rows(rows, dpi="on", operator=" MTS ", region="цфо") == [on]
    assert filter_rows(rows, dpi="any") == rows
    assert filter_rows(rows, operator="mt") == []
    with pytest.raises(ValueError):
        filter_rows(rows, dpi="disabled")
    with pytest.raises(ValueError):
        filter_rows(rows, status="bad")


def test_partial_is_separate_even_with_success_flag():
    partial = row(ok=False, fail_reason="targets_partial")
    mixed = row(targets=[{"ok": True}, {"ok": False}])
    failure = row(ok=False)
    rows = [row(), partial, mixed, failure]
    assert filter_rows(rows, status="ok") == [row()]
    assert filter_rows(rows, status="failed") == [failure]
    assert filter_rows(rows, status="partial") == [partial, mixed]
    summary = summarize(rows)
    assert [summary[k] for k in ("total", "ok", "partial", "failed")] == [4, 1, 2, 1]
    assert summary["by_profile"]["office"]["partial"] == 2


def test_summary_unknown_modes_and_metric_samples():
    rows = [
        row(tcp_latency_ms=25, speed_mbps=1),
        row(tcp_latency_ms=5, operator="MTS", channel_state="DPI_ON", speed_mbps=float("nan")),
        row(tcp_latency_ms=True, operator="other", channel_state="unexpected", speed_mbps=-1),
        row(ok=False, tcp_latency_ms=900, speed_mbps=0),
    ]
    summary = summarize(rows)
    assert summary["by_operator"]["mts"]["total"] == 3
    assert summary["by_mode"]["off"]["failed"] == 1
    assert summary["by_mode"]["on"]["ok"] == summary["by_mode"]["unknown"]["ok"] == 1
    assert summary["ok_tcp_latency_ms"] == {"samples": 2, "median": 15}
    assert summary["ok_speed_mbps"] == {"samples": 1, "median": 1}
    json.dumps(summary, allow_nan=False)
    assert summarize([])["ok_speed_mbps"] == {"samples": 0, "median": None}


def test_paired_status_and_address_changes_are_independent():
    before = [
        row(ok=False),
        row(operator="a"),
        row(operator="b"),
    ]
    after = [
        row(operator="a", ok=False, fail_reason="targets_partial"),
        row(operator="b", server_addr="192.0.2.1:443"),
        row(operator="MTS", server_addr="two.example.org:443", fail_reason="targets_partial"),
    ]
    report = compare(before, after)
    assert report["matched"] == 3
    assert report["regressed"] == report["improved"] == report["unchanged"] == 1
    assert report["address_changes"] == 2
    assert report["changes"][-1]["address_after"] == "two.example.org:443"
    assert report == compare(before[::-1], after[::-1])


@pytest.mark.parametrize(
    "change",
    [{"channel_state": "DPI_ON"}, {"server_name": "999"}, {"operator": "other"}, {"region": "ЮФО"}],
)
def test_different_conditions_never_pair(change):
    report = compare([row()], [row(ok=False, **change)])
    assert report["matched"] == 0
    assert report["only_before"] == report["only_after"] == 1


def test_unknown_conditions_and_duplicates_excluded_before_matching():
    unknown = [row(channel_state=None), row(operator="unknown"), row(region="")]
    before = [row(), row(ok=False), *unknown]
    report = compare(before, [row(), *unknown])
    assert report["matched"] == report["only_after"] == report["only_before"] == 0
    assert report["unknown_before"] == report["unknown_after"] == 3
    assert report["duplicate_keys"] == report["excluded_duplicates_after"] == 1
    assert report["excluded_duplicates_before"] == 2
    assert report["duplicates"][0]["before"] == 2


def test_bounded_output_does_not_forward_configs_or_errors():
    private = "vless://secret@example.org:443"
    before = [row(server_name=str(i), server_addr=private, config=private) for i in range(100)]
    after = [row(server_name=str(i), ok=False, fail_reason=private) for i in range(100)]
    summary = summarize(before + [row(server_name=private)])
    report = compare(before, after)
    assert summary["by_profile_omitted"] + len(summary["by_profile"]) == 101
    assert summary["by_profile_omitted"] > 0
    assert report["regressed"] == report["changes_omitted"] + len(report["changes"]) == 100
    assert report["changes_omitted"] > 0
    assert report["unknown_address"] == 100
    assert "secret" not in json.dumps([summary, report], allow_nan=False)
