"""Boundary tests using a synthetic Paper tape without broker or account access."""
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_episode_cooldown as rule
import track_paper_episode_cooldown as tracker


START = rule.time("2026-12-02T10:00:00-05:00")


def at(minutes):
    return START + timedelta(minutes=minutes)


def episode(opened, closed, cash, submitted=None):
    return rule.Episode(
        "EXAMPLE", at(opened if submitted is None else submitted), at(opened),
        cash=Decimal(cash), closed=at(closed) if closed is not None else None,
    )


def from_fills(trades):
    fills, orders = [], {}
    for index, (minute, side, qty, price) in enumerate(trades):
        key = str(index)
        orders[key] = at(minute).isoformat()
        fills.append(dict(activity_type="FILL", id=key, order_id=key, symbol="EXAMPLE",
                          transaction_time=orders[key], side=side, qty=str(qty), price=str(price)))
    return rule.episodes_from_tape(fills, orders, at(-5))["EXAMPLE"]


class EpisodeCooldownTest(unittest.TestCase):
    def test_scale_in_reversal_and_cover_split_at_flat(self):
        seq = from_fills([(0, "buy", 2, 100), (1, "buy", 3, 102),
                          (2, "sell", 8, 105), (3, "buy_to_cover", 3, 103)])
        self.assertEqual([e.cash for e in seq], [19, 6])
        self.assertEqual([e.quantity for e in seq], [0, 0])
        self.assertEqual(seq[0].closed, seq[1].opened)
        self.assertEqual([e.turnover for e in seq], [1031, 624])
        self.assertEqual(sum(e.fees for e in seq), 840 * rule.SELL_FEE_RATE + 4 * rule.FILL_FEE)

    def test_submission_at_or_before_second_exit_uses_no_future_information(self):
        for submitted in [1.5, 2]:
            with self.subTest(submitted=submitted):
                seq = [episode(0, 1, -2), episode(1, 2, -3),
                       episode(3, 4, -5, submitted=submitted), episode(5, 6, 1)]
                triggers = rule.apply_cooldown({"EXAMPLE": seq})
                self.assertEqual(len(triggers), 1)
                self.assertEqual([e.skipped for e in seq], [False, False, False, True])

    def test_whole_position_stays_skipped_after_window_expires(self):
        seq = from_fills([(0, "buy", 1, 10), (1, "sell", 1, 9),
                          (2, "buy", 1, 10), (3, "sell", 1, 9),
                          (4, "buy", 1, 10), (37, "buy", 2, 9), (40, "sell", 3, 8),
                          (41, "buy", 1, 7)])
        rule.apply_cooldown({"EXAMPLE": seq})
        self.assertEqual([e.skipped for e in seq], [False, False, True, False])
        self.assertEqual((seq[2].closed, seq[2].quantity, seq[2].cash), (at(40), 0, -4))
        self.assertIsNone(seq[3].closed)
        self.assertEqual(seq[3].quantity, 1)

    def test_shadow_losses_do_not_rearm_and_exact_expiry_is_eligible(self):
        seq = [episode(0, 1, -1), episode(1, 2, -1), episode(3, 4, -20),
               episode(5, 6, -30), episode(32, 33, 10)]
        triggers = rule.apply_cooldown({"EXAMPLE": seq})
        self.assertEqual(len(triggers), 1)
        self.assertEqual([e.skipped for e in seq], [False, False, True, True, False])

    def test_forward_inherited_position_counts_only_after_exit(self):
        first = START.date()
        # Two losses before activation, an overnight holding, two trades after activation.
        seq = [episode(-1500, -1490, -3), episode(-1480, -1470, -3),
               episode(-1460, 1, -8), episode(2, 3, 0), episode(4, 5, 8)]
        seq[3].fees = Decimal("0.01")
        triggers = rule.apply_cooldown({"EXAMPLE": seq}, first)
        self.assertEqual([t["started_et"] for t in triggers], [at(3).isoformat()])
        self.assertEqual([e.skipped for e in seq], [False, False, False, False, True])
        with patch.object(tracker, "close_review", return_value={}):
            result = tracker.day_record(str(first), at(-14 * 60), at(10), seq,
                                        triggers, [], [], first)
        self.assertEqual(result["input_integrity"]["inherited_premarked_episodes_excluded"], 1)
        comparison = result["closed_episode_comparison"]
        self.assertEqual((comparison["completed"], comparison["skipped"]), (2, 1))
        self.assertEqual(comparison["difference_with_no_fee_credit"], -8)
