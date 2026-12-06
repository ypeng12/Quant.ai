import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from research_technology_events_dec1 import PROTOCOL, align, classify, index_rows, stats


def rules():
    return {
        k: re.compile(v, re.I)
        for k, v in json.loads(PROTOCOL.read_bytes())["title_regex"].items()
    }


def test_classification_separates_intent_and_execution():
    p = rules()
    assert classify("Provider Deploys AI Platform at Customer Site", p) == "commercial"
    assert (
        classify("Provider Plans to Deploy AI Platform at Customer Site", p)
        == "general"
    )
    assert classify("Company Presents New AI Architecture", p) == "general"
    assert classify("Quarterly Financial Results for AI Company", p) is None
    assert classify("Annual General Meeting", p) is None


def test_real_publisher_markup_and_common_calendar_date():
    amd = b'<div class="media-body"><div class="media-heading"><a href="/release">Chip</a></div><div class="date"><time>Nov 16, 2026 2:00 pm EST</time></div></div>'
    nvda = b'<div class="index-item-text"><span class="index-item-text-info-date">November 16, 2026</span><h3 class="index-item-text-title"><a href="/news/x">AI Platform</a></h3></div>'
    assert index_rows(amd, "AMD", "https://ir.amd.com/")[0]["date"] == "2026-11-16"
    assert (
        index_rows(nvda, "NVDA", "https://nvidianews.nvidia.com/")[0]["url"]
        == "https://nvidianews.nvidia.com/news/x"
    )


def test_dedup_event_windows_and_earnings_control():
    dates = [
        "2026-03-05",
        "2026-03-06",
        "2026-03-09",
        "2026-03-10",
        "2026-03-11",
        "2026-03-12",
        "2026-03-13",
    ]

    def article(day, title):
        return dict(
            date=day, symbol="AMD", title=title, url="https://issuer.example/" + title
        )

    rows = [
        article("2026-03-06", "Team Deploys AI Software"),
        article("2026-03-07", "Team Adopts AI Software"),
        article("2026-03-09", "Team Adopts AI Software"),
        article("2026-03-09", "AI Platform Announced"),
        article("2026-03-10", "New AI Platform"),
        article("2026-03-10", "Quarterly Financial Results"),
    ]
    bars = {s: {d: [100, 101, 5000] for d in dates} for s in ["AMD", "SPY"]}
    events, _, dropped = align(rows, dates, bars, rules(), "2026-03-13")
    assert len(events) == 1
    assert (
        events[0]["entry"] == "2026-03-09"
        and events[0]["outcomes"]["3"]["exit"] == "2026-03-11"
    )
    assert len(events[0]["articles"]) == 2
    assert dropped == {"mixed_technology_cluster": 1, "issuer_earnings_same_entry": 1}
    assert stats(events, 3, 5)["mean_net_less_spy"] == pytest.approx(
        1.01 * (1 - 0.0005) / (1 + 0.0005) - 1.01
    )
