from datetime import datetime, timezone

import pytest

from scripts.research_filing_reaction_dec1 import economic_return, event_outcome, first_filings, first_session, label, stats


def fact(value, year, accession, form="10-Q"):
    return dict(start=f"{year}-01-01", end=f"{year}-03-31", accn=accession, form=form,
                val=value, filed="2026-05-14")


def test_no_later_accession_used_to_complete_yoy():
    accession = "0000000001-26-000001"
    later = "0000000001-26-000002"
    filing = dict(report_end="2026-03-31", accession=accession, form="10-Q", filed="2026-05-14")
    revenue = [fact(100,2026,accession), fact(150,2025,later)]
    profit = [fact(-5,2026,accession), fact(-10,2025,accession)]
    data = {"us-gaap": {"Revenues": {"units": {"USD":revenue}},
                        "OperatingIncomeLoss": {"units":{"USD":profit}}}}
    assert label(data,filing) == (None,"revenue_or_prior_missing")
    revenue.append(fact(75,2025,accession))
    value, error = label(data,filing)
    assert not error and value["group"]=="both_up"
    assert value["measures"]["operating_income"]["yoy_pct"] is None
    revenue[-1]["filed"] = "2026-06-01"
    assert label(data,filing) == (None,"filing_date_or_accession_mismatch")


def test_original_earliest_report_selects_same_issuer_period_once():
    ids = [f"0000000001-26-00000{i}" for i in (3,2,1)]
    table = dict(form=["10-Q/A","10-Q","10-Q"],reportDate=["2026-03-31"]*3,
                 filingDate=["2026-05-15","2026-05-14","2026-05-13"],
                 acceptanceDateTime=["2026-05-15T20:05:00Z","2026-05-14T15:10:00Z","2026-05-13T20:00:00Z"],
                 accessionNumber=ids,primaryDocument=["quarter.htm"]*3)
    assert [r["accession"] for r in first_filings([table])] == [ids[-1]]


def test_opening_buffer_rolls_postclose_and_last_minute_reports():
    opens = [datetime(2026,11,d,14,30,tzinfo=timezone.utc) for d in (25,27,30)]
    assert first_session(opens,"2026-11-25T14:20:00Z")==0
    assert first_session(opens,"2026-11-25T14:20:01Z")==1
    assert first_session(opens,"2026-11-25T23:00:00Z")==1
    assert first_session(opens,"2026-11-27T20:00:00Z")==2


def test_horizon_requires_contiguous_prices_and_uses_same_interval_for_spy():
    days = [f"2026-06-{i:02d}" for i in range(1,25)]
    raw = {"A": {d:[100,100,2e6] for d in days}}
    adj = {"A":{d:[50,52,2e6] for d in days}, "SPY":{d:[100,101,2e6] for d in days}}
    result, error = event_outcome("A",20,days,raw,adj)
    assert not error and result["third_close"]==days[22]
    assert result["returns"][1][5]["excess"]==pytest.approx(economic_return(52/50,5)-.01)
    del adj["SPY"][days[21]]
    assert event_outcome("A",20,days,raw,adj)[1]=="missing_stock_or_spy_bars"


def test_equal_issuer_comparison_needs_both_groups():
    rows = []
    for symbol,g,e in [("A","both_up",1),("A","both_up",1),("A","both_down",0),
                        ("B","both_up",0),("B","mixed_or_flat",1),("C","both_up",3)]:
        rows.append(dict(symbol=symbol,group=g,returns={1:{5:dict(net=e+1,spy=1,excess=e)}}))
    out = stats(rows,1,5)
    assert out["group"]["both_up"]["events"]==4
    assert out["within_issuer"]["comparable_issuers"]==2
    assert out["within_issuer"]["both_up_minus_other_equal_issuer_mean"]==0.
