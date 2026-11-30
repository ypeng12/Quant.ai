from scripts.research_catalyst_intraday import align_events, metrics


def article(
    ident,
    *,
    ready,
    received=None,
    reviewed=None,
    created=None,
    eligible=True,
    title=None,
):
    return {
        "id": ident,
        "symbol": "NVDA",
        "headline_hash": title or ident,
        "event_type": "test",
        "direction": 0,
        "eligible": eligible,
        "published": created or ready,
        "updated": ready,
        "received": received or ready,
        "reviewed": reviewed or received or ready,
    }


def test_arrival_rounding_expiry_duplicate_and_version_cancellation():
    day = "2026-11-20"

    def t(time):
        return f"{day}T{time}-05:00"

    rows = [
        article("1", ready=t("09:20:00"), title="same"),
        article("2", ready=t("09:21:00"), title="same"),
        article("3", ready=t("09:30:01")),
        article("4", ready=t("09:28:00"), created=t("05:39:59")),
        article("5", ready=t("09:25:00")),
        article("5", ready=t("09:35:00"), received=t("09:35:02"), eligible=False),
        article("6", ready=t("09:25:00"), reviewed=t("16:30:00")),
    ]

    def lookup(news):
        return {x["id"]: x for x in news}

    proxy = lookup(align_events(rows, [day], "vendor_proxy")[day])
    actual = lookup(align_events(rows, [day], "observed")[day])
    assert set(proxy) == {"1", "3", "6"} and set(actual) == {"1", "3"}
    assert proxy["1"]["available_slot"] == 0
    assert proxy["3"]["available_slot"] == 2 and actual["3"]["available_slot"] == 1


def test_equity_tail_counts_include_flat_days_and_event_direct_is_separate():
    daily = [
        dict(
            day="a",
            start=50000,
            end=53000,
            net=3000,
            cost=9,
            fills=[],
            decisions=[],
            event_net=0,
        ),
        dict(
            day="b",
            start=53000,
            end=53000,
            net=0,
            cost=0,
            fills=[],
            decisions=[],
            event_net=0,
        ),
        dict(
            day="c",
            start=53000,
            end=50000,
            net=-3000,
            cost=8,
            fills=[{"sleeve": "catalyst_base", "action": "entry"}],
            decisions=[],
            event_net=-3000,
        ),
    ]
    report = metrics(daily, [{**d, "net": 0} for d in daily], 4)
    assert report["median"] == 0 and report["flat_days"] == 1
    assert report["above"] == report["below"] == {"2000": 1, "3000": 1, "10000": 0}
    assert report["drawdown_usd"] == -3000 and report["event_pnl"] == -3000
    assert report["exposure_and_resizing_net"] == 3000
