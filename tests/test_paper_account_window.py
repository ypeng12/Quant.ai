import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from plot_paper_account_pnl import validate
from report_paper_account_window import NY, build_window, collect, nonfill_activities


class AccountWindowTests(unittest.TestCase):
    def setUp(self):
        self.dates = ["2026-11-25", "2026-11-27", "2026-11-30"]
        self.calendar = [dict(date=d, close=c) for d, c in zip(self.dates, ["16:00", "13:00", "16:00"])]
        marks = [datetime.fromisoformat(d + "T20:00").replace(tzinfo=NY).timestamp() for d in self.dates]
        self.history = dict(timeframe="1D", timestamp=marks, equity=[1000, 1120, 1115], profit_loss=[0, 20, -5])
        self.activities = [dict(id="deposit", date="2026-11-26", activity_type="CSD", net_amount="100")]
        self.now = datetime(2026, 12, 1, 10, tzinfo=NY)

    def test_flow_on_holiday_is_removed_and_fee_counted_once(self):
        self.activities.append(dict(id="fee", date="2026-11-30", activity_type="FEE", net_amount="-1"))
        report = build_window(self.calendar, self.history, self.activities, self.now)
        self.assertEqual(report["total_pnl"], 15)
        self.assertIsNone(report["total_return_pct"])
        self.assertEqual(report["fees_booked_usd"], -1)
        self.assertEqual([r["pnl"] for r in validate(report)], [20, -5])

    def test_partial_day_uses_the_account_and_validates_previous_close(self):
        now = datetime(2026, 11, 27, 12, 17, tzinfo=NY)
        current = dict(equity="1119", last_equity="1000", currency="USD")
        hist = {k: v[:1] if isinstance(v, list) else v for k, v in self.history.items()}
        report = build_window(self.calendar[:2], hist, self.activities, now, current)
        self.assertEqual(validate(report)[0]["mark_state"], "intraday")
        self.assertEqual(report["total_pnl"], 19)
        report = build_window(self.calendar[:2], hist, self.activities, now.replace(hour=14), current)
        self.assertEqual(report["rows"][0]["mark_state"], "after_close")
        current["last_equity"] = "900"
        with self.assertRaisesRegex(ValueError, "previous close"):
            build_window(self.calendar[:2], hist, self.activities, now, current)

    def test_unknown_activity_and_unmatched_eod_refuse_a_total(self):
        self.activities.append(dict(id="transfer", date=self.dates[-1], activity_type="ACATS", net_amount="9"))
        with self.assertRaisesRegex(ValueError, "Unclassified"):
            build_window(self.calendar, self.history, self.activities, self.now)
        self.history["profit_loss"][-1] = 4
        with self.assertRaisesRegex(ValueError, "disagree"):
            build_window(self.calendar, self.history, self.activities[:1], self.now)

    def test_pagination_keeps_late_adjustment_on_the_next_page(self):
        calls = []

        def get(_, params):
            calls.append(params.get("page_token"))
            if params.get("page_token") is None:
                return [dict(id=str(i), activity_type="FILL") for i in range(100)]
            return self.activities

        self.assertEqual(nonfill_activities(get, self.now, self.now), self.activities)
        self.assertEqual(calls, [None, "99"])

    def test_historical_query_includes_fees_posted_after_the_window(self):
        def get(url, params, **_):
            if url.endswith("/calendar"):
                data = self.calendar
            elif url.endswith("/history"):
                data = self.history
            else:
                self.assertEqual(datetime.fromisoformat(params["until"]), self.now)
                data = self.activities + [dict(id="late-fee", date="2026-11-30", activity_type="FEE", net_amount="-1")]
            return Mock(status_code=200, json=lambda: data)

        fixed = self.now

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed

        with patch("report_paper_account_window.datetime", Clock):
            report = collect(date(2026, 11, 30), 2, Mock(get=get))
        self.assertEqual(report["fees_booked_usd"], -1)
        self.assertEqual(report["total_pnl"], 15)


if __name__ == "__main__":
    unittest.main()
