"""HTTP contract for simulation only, including the last completed bar cutoff."""

from copy import deepcopy
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.app.opening_activity_decision import router

APP = FastAPI()
APP.include_router(router)
CLIENT = TestClient(APP)
URL = "/api/research/opening_activity/decision"


def payload(as_of_slot):
    prices = [
        (100, 100.4),
        (100.4, 100.5),
        (100.5, 100.6),
        (100.6, 101.4),
        (101.4, 101.7),
        (101.7, 101.8),
        (102.0, 102.2),
    ]
    bars = [
        dict(
            slot=i, open=o, high=max(101, o, c), low=min(99, o, c), close=c, volume=1500
        )
        for i, (o, c) in enumerate(prices[: as_of_slot + 1])
    ]
    result = dict(
        as_of_slot=as_of_slot,
        equity=50000,
        bars_by_symbol={s: deepcopy(bars) for s in ("NVDA", "SNDK", "TSLA")},
    )
    if as_of_slot >= 2:
        result["opening_ratios"] = {"NVDA": 2.1, "SNDK": 0.8, "TSLA": 0.75}
    return result


def evaluate(body):
    response = CLIENT.post(URL, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_default_uses_first_eligible_and_keeps_pending_targets_separate_from_fills():
    before = evaluate(payload(5))
    assert before["mode"] == "first_eligible"
    assert before["strategy_id"] == "opening_activity.first_eligible.v1"
    assert (
        before["pending"][0]["sleeve"] == "press"
        and before["targets"]["filled_shares"]["press"]["NVDA"] == 0
    )
    assert before["targets"]["next_open_intended_shares"]["press"]["NVDA"] > 0
    assert {f["sleeve"] for f in before["simulated_fills"]} == {"base"}
    for mode in ("fixed", "confirmed"):
        assert evaluate({**payload(5), "mode": mode})["pending"] == []
    after = evaluate(payload(6))
    assert not after["pending"]
    assert (
        after["simulated_fills"][-1]["sleeve"] == "press"
        and after["simulated_fills"][-1]["price"] == 102.0
    )
    assert after["positions"]["NVDA"] == sum(
        v["NVDA"] for v in after["targets"]["filled_shares"].values()
    )
    assert after["ending_equity"] == pytest.approx(
        50000 + sum(x["net_pnl"] for x in after["sleeves"].values())
    )


def test_preopening_avoids_lookahead_and_excludes_unknown_values():
    body = payload(1)
    r = evaluate(body)
    assert r["state"] == "waiting_for_opening" and r["pending"] == []
    body["opening_ratios"] = {"NVDA": 1, "SNDK": 1, "TSLA": 1}
    assert CLIENT.post(URL, json=body).status_code == 422


def test_trailing_exit_targets_only_the_add_until_next_open():
    body = payload(6)
    body.update(exit_mode="trail_add", as_of_slot=8)
    for series in body["bars_by_symbol"].values():
        for slot, close in [(7, 106.0), (8, 103.0)]:
            opening = series[-1]["close"]
            series.append(
                dict(
                    slot=slot,
                    open=opening,
                    close=close,
                    high=max(close, opening),
                    low=min(close, opening),
                    volume=1600,
                )
            )
    decision = evaluate(body)
    assert decision["exit_mode"] == "trail_add"
    assert decision["pending"][0]["reason"] == "press_trailing_exit"
    assert decision["targets"]["next_open_intended_shares"]["press"]["NVDA"] == 0
    assert decision["targets"]["filled_shares"]["press"]["NVDA"] > 0
    assert decision["targets"]["next_open_intended_shares"]["base"]["NVDA"] > 0
    assert evaluate({**body, "exit_mode": "midpoint"})["pending"] == []


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.update(as_of_slot=4),
        lambda d: d["bars_by_symbol"]["NVDA"].pop(2),
        lambda d: d["bars_by_symbol"]["NVDA"][2].update(slot=1),
        lambda d: d["bars_by_symbol"]["SNDK"][1].update(low=125),
        lambda d: d["bars_by_symbol"].update(UNKNOWN=[]),
        lambda d: d["opening_ratios"].pop("TSLA"),
        lambda d: d.update(mode="unregistered"),
        lambda d: d.update(exit_mode="unregistered"),
        lambda d: d.update(equity=-1),
        lambda d: d.update(cost_bps=999),
        lambda d: d.update(execute=True),
    ],
)
def test_bad_input_is_rejected(change):
    body = payload(5)
    change(body)
    assert CLIENT.post(URL, json=body).status_code == 422


def test_numeric_overflow_is_a_validation_error_and_never_echoes_price_rows():
    response = CLIENT.post(
        URL,
        content='{"as_of_slot":-1,"equity":1e999,"bars_by_symbol":{"NVDA":[],"TSLA":[],"SNDK":[]}}',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422
    assert all("input" not in err for err in response.json()["detail"])
    body = payload(5)
    body["as_of_slot"] = 4
    rejected = CLIENT.post(URL, json=body)
    assert rejected.status_code == 422 and "101.8" not in rejected.text
