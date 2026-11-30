"""Synthetic ten-session split invariants; no observed labels, fitting or I/O."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest

from research.financial_sentiment_using_prices.price_labels import build_labels, make_time_split
from research.financial_sentiment_using_prices.tests.test_price_labels import DAYS, dataset, local, observation


SYMBOLS = tuple(f"SYN{i}" for i in range(7))
CUTOFF = "2026-11-02T09:00:00-05:00"
START = "2026-11-02T09:30:00-05:00"
END = "2026-11-05T09:30:00-05:00"


def panel_fixture(symbols, indices=range(25), *, reverse=False):
    data = dataset([observation(i, symbol) for i in indices for symbol in symbols])
    for company, symbol in enumerate(symbols):
        data["prices"].extend({"symbol": symbol, "session_date": day,
            "open_value": 100 + 20 * company + i, "return_basis": "total_return_index",
            "available_at": local(day, "09:31:00"),
            "provenance_id": f"synthetic-panel:{symbol}:{day}"} for i, day in enumerate(DAYS))
    if reverse:
        data["observations"].reverse()
    return data


def delay_receipt(data, symbol, microseconds):
    """Index10 exits at20, before the DST-changing weekend; arrival is delayed."""
    cutoff = datetime.fromisoformat(CUTOFF).astimezone(timezone.utc)
    received = (cutoff + timedelta(microseconds=microseconds)).isoformat()
    point = next(p for p in data["prices"] if p["symbol"] == symbol and p["session_date"] == DAYS[20])
    point["available_at"] = received
    return received


def split_data(data, *, utc=False):
    labels = build_labels(data, horizon_sessions=10)
    boundaries = (CUTOFF, START, END)
    if utc:
        boundaries = tuple(datetime.fromisoformat(t).astimezone(timezone.utc).isoformat() for t in boundaries)
    return labels, make_time_split(labels, *boundaries)


class SessionBoundaryTests(unittest.TestCase):
    def test_company_row_density_and_input_order_do_not_change_session_membership(self):
        for count in [1, 2, 7]:
            for reverse in [False, True]:
                with self.subTest(companies=count, reverse=reverse):
                    symbols = SYMBOLS[:count];data = panel_fixture(symbols, reverse=reverse);before = deepcopy(data)
                    labels, split = split_data(data)
                    self.assertTrue(all(r["status"] == "Eligible" and r["label_status"] == "Available" for r in labels))
                    self.assertEqual(len(split["train"]), 12 * count)
                    self.assertEqual(len(split["test"]), 3 * count)
                    self.assertEqual(len(split["excluded"]), 10 * count)
                    by_id = {r["sample_id"]: r for r in labels}
                    for symbol in symbols:
                        self.assertEqual(sorted(r["decision_session"] for r in split["train"] if r["symbol"] == symbol), DAYS[:12])
                        self.assertEqual(sorted(r["decision_session"] for r in split["test"] if r["symbol"] == symbol), DAYS[22:25])
                        purged = [by_id[r["sample_id"]]["decision_session"] for r in split["excluded"]
                                  if by_id[r["sample_id"]]["symbol"] == symbol]
                        self.assertEqual(sorted(purged), DAYS[12:22])
                    self.assertEqual({reason for r in split["excluded"] for reason in r["reasons"]},
                                     {"training_label_not_mature_before_cutoff"})
                    self.assertEqual(data, before)

    def test_company_receipt_microsecond_boundary_across_dst_is_timestamp_based(self):
        for microseconds in [-1, 0, 1]:
            for utc in [False, True]:
                with self.subTest(microseconds=microseconds, utc=utc):
                    data = panel_fixture(SYMBOLS[:2], [10, 22]);received = delay_receipt(data, "SYN0", microseconds)
                    labels, split = split_data(data, utc=utc)
                    old = next(r for r in labels if r["sample_id"] == f"SYN0:{DAYS[10]}")
                    self.assertEqual(old["exit_at"], "2026-10-29T13:30:00Z")
                    self.assertEqual(old["label_available_at"], received.replace("+00:00", "Z"))
                    self.assertEqual(next(r for r in split["test"] if r["symbol"] == "SYN0")["entry_at"],
                                     "2026-11-02T14:30:00Z")
                    expected = {f"SYN1:{DAYS[10]}"}
                    if microseconds < 0:
                        expected.add(f"SYN0:{DAYS[10]}")
                    self.assertEqual({r["sample_id"] for r in split["train"]}, expected)
                    self.assertEqual({r["sample_id"] for r in split["test"]}, {f"{s}:{DAYS[22]}" for s in SYMBOLS[:2]})
                    self.assertEqual({r["sample_id"] for r in split["excluded"]},
                                     set() if microseconds < 0 else {f"SYN0:{DAYS[10]}"})

    def test_shared_benchmark_receipt_controls_all_company_labels_without_row_gap(self):
        for microseconds in [-1, 0, 1]:
            with self.subTest(microseconds=microseconds):
                data = panel_fixture(SYMBOLS[:2], [10, 22]);received = delay_receipt(data, "SPY", microseconds)
                labels, split = split_data(data)
                old = [r for r in labels if r["decision_session"] == DAYS[10]]
                self.assertEqual({r["label_available_at"] for r in old}, {received.replace("+00:00", "Z")})
                self.assertEqual(len(split["train"]), 2 if microseconds < 0 else 0)
                self.assertEqual(len(split["test"]), 2)
                self.assertEqual({r["sample_id"] for r in split["excluded"]},
                                 set() if microseconds < 0 else {f"{s}:{DAYS[10]}" for s in SYMBOLS[:2]})


if __name__ == "__main__":
    unittest.main()
