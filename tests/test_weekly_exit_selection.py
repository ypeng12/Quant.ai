from datetime import date, timedelta
from scripts.research_weekly_exit_selection import MODES, build_calendar


def trading_days(count):
    result = []
    day = date(2025, 3, 24)
    while len(result) < count:
        if day.weekday() < 5:
            result.append(day.isoformat())
        day += timedelta(days=1)
    return result


def test_future_and_current_week_changes_cannot_change_this_weeks_choice():
    dates = trading_days(65)
    pnl = {mode: [0.0] * len(dates) for mode in MODES}
    pnl["trail_add"] = [0.01] * len(dates)
    original, _ = build_calendar(dates, pnl)
    assert original[dates[39]] == "midpoint" and original[dates[40]] == "trail_add"
    pnl["both"][40:] = [10.0] * (len(dates) - 40)
    perturbed, weeks = build_calendar(dates, pnl)
    assert [perturbed[d] for d in dates[:45]] == [original[d] for d in dates[:45]]
    assert perturbed[dates[45]] == "both"
    assert (
        weeks[8]["history_from"] == dates[0]
        and weeks[8]["history_through"] == dates[39]
    )


def test_ties_use_the_full_prioritized_order():
    dates = trading_days(49)
    pnl = {m: [0.0] * len(dates) for m in MODES}
    assert build_calendar(dates, pnl)[0][dates[40]] == "midpoint"
    for m in ["trail_add", "confirm_midpoint", "both"]:
        pnl[m] = [0.1] * len(dates)
    assert build_calendar(dates, pnl)[0][dates[40]] == "trail_add"
