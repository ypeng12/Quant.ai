"""Pair MSML610 issuer-headline tone with the opening strategy using archived inputs.

Trade prices and FinBERT text inference remain separate. Vendor-clock research is
counterfactual. The received clock additionally requires the recorded completion
of text inference. No brokerage or network calls are made by this program.
"""

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path
from statistics import mean
import sys

if __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from research_opening_activity import COMMON, NY, slots
from research_opening_press import load_history
from app.research.opening_press import run_opening_press_day

WINDOWS = {
    "development": ("2026-04-29", "2026-07-31"),
    "evaluation": ("2026-08-03", "2026-11-19"),
}
ARMS = (
    "price",
    "veto_opposed",
    "reversed_veto",
    "directional_presence",
    "require_alignment",
    "calibrated_veto",
)


def instant(value):
    value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("Timezone-aware source clocks are required")
    return value.astimezone(timezone.utc)


def direction(row):
    score = row["score"]
    if abs(score) < 0.35 or max(row["positive"], row["negative"]) <= row["neutral"]:
        return 0
    return 1 if score > 0 else -1


def market_open(day):
    return datetime.combine(datetime.fromisoformat(day).date(), time(9, 30), NY)


class ToneHistory:
    def __init__(self, rows, delay, clock):
        self.rows = defaultdict(list)
        self.times = {}
        for source in rows:
            row = dict(source)
            created, updated = instant(row["created_at"]), instant(row["updated_at"])
            if updated < created or row["symbol"] not in COMMON:
                raise ValueError("Malformed tone observation")
            ready = updated + timedelta(minutes=delay)
            if clock == "received":
                if not row.get("actual_received_at") or not row.get("scored_at"):
                    continue
                ready = max(
                    ready, instant(row["actual_received_at"]), instant(row["scored_at"])
                )
            if not math.isfinite(row["score"]) or abs(row["score"]) > 1:
                raise ValueError("Invalid tone score")
            row.update(ready=ready, published=created, sign=direction(row))
            self.rows[row["symbol"]].append(row)
        for symbol, entries in self.rows.items():
            entries.sort(key=lambda r: (r["ready"], str(r["id"])))
            self.times[symbol] = [r["ready"] for r in entries]

    def latest(self, symbol, when):
        entries = self.rows[symbol]
        index = bisect_right(self.times.get(symbol, []), when)
        oldest = when - timedelta(hours=4)
        for i in range(index - 1, -1, -1):
            row = entries[i]
            if row["ready"] < oldest:
                break
            if row["published"] >= oldest:
                return row
        return None


def label_events(history, tapes, spy):
    """Use distinct issuer/30-minute intervals; later stories in one bucket replace earlier ones."""
    buckets = {}
    for sym, rows in history.rows.items():
        seen = set()
        for row in rows:
            day = row["ready"].astimezone(NY).date().isoformat()
            if day not in tapes or day not in spy:
                continue
            op = market_open(day)
            i = max(0, math.ceil((row["ready"] - op).total_seconds() / 300))
            if i + 6 > 77 or op + timedelta(minutes=5 * i) - row[
                "published"
            ] > timedelta(hours=4):
                continue
            identity = day, row["text_hash"]
            if identity in seen:
                continue
            seen.add(identity)
            buckets[(sym, day, i)] = row
    labels = []
    next_free = {}
    for (sym, day, i), row in sorted(buckets.items()):
        if not row["sign"] or i < next_free.get((sym, day), 0):
            continue
        prices = tapes[day][0][sym]
        market = spy[day]
        stock_return = prices[i + 6][0] / prices[i][0] - 1
        market_return = market[str(i + 6)] / market[str(i)] - 1
        labels.append(
            dict(
                symbol=sym,
                day=day,
                slot=i,
                id=row["id"],
                score=row["score"],
                sign=row["sign"],
                excess=stock_return - market_return,
                stock_return=stock_return,
                market_return=market_return,
            )
        )
        next_free[(sym, day)] = i + 6
    return labels


def calibration(labels, day):
    coefficients = {}
    for sym in COMMON:
        prior = [r for r in labels if r["symbol"] == sym and r["day"] < day]
        if len(prior) >= 20 and len({r["day"] for r in prior}) >= 10:
            coefficients[sym] = sum(r["score"] * r["excess"] for r in prior) / sum(
                r["score"] ** 2 for r in prior
            )
    return coefficients


def allowed(arm, side, sign, adjusted):
    if arm == "price":
        return True
    if arm == "veto_opposed":
        return side * sign >= 0
    if arm == "reversed_veto":
        return side * sign <= 0
    if arm == "directional_presence":
        return sign != 0
    if arm == "require_alignment":
        return side * sign > 0
    if arm == "calibrated_veto":
        return adjusted is None or side * adjusted > -0.0002
    raise ValueError("Unknown comparison arm")


def replay(days, tapes, history, labels, arm, cost, initial):
    capital = peak = initial
    dd = 0.0
    daily = []
    decisions = []
    for day in days:
        by_symbol, ratios = tapes[day]
        coefficients = calibration(labels, day)
        start = capital
        op = market_open(day)

        def check(sym, side, sleeve, slot):
            when = op + timedelta(minutes=5 * (slot + 1))
            row = history.latest(sym, when)
            sign = row["sign"] if row else 0
            forecast = None
            if sign and sym in coefficients:
                forecast = max(-0.0005, min(0.0005, coefficients[sym] * row["score"]))
            permit = allowed(arm, side, sign, forecast)
            decisions.append(
                dict(
                    day=day,
                    at=when.isoformat(),
                    symbol=sym,
                    side=side,
                    sleeve=sleeve,
                    allowed=permit,
                    sign=sign,
                    source_id=row["id"] if row else None,
                    score=row["score"] if row else None,
                    forecast_bps=None if forecast is None else 10000 * forecast,
                )
            )
            return permit

        result = run_opening_press_day(
            by_symbol, ratios, equity=start, cost_bps=cost, allow_opening_action=check
        )
        if result["state"] != "complete" or result["positions"] or result["pending"]:
            raise ValueError("Unsettled end of day")
        capital = result["ending_equity"]
        peak = max(capital, peak)
        dd = min(dd, capital / peak - 1)
        daily.append(
            dict(
                day=day,
                net=result["net_pnl"],
                end=capital,
                gross=result["gross_pnl"],
                costs=result["cost"],
                fills=len(result["events"]),
            )
        )
    return (
        dict(
            sessions=len(days),
            net=capital - initial,
            mean_daily=(capital - initial) / len(days),
            drawdown=dd,
            worst=min(r["net"] for r in daily),
            best=max(r["net"] for r in daily),
            up_2000=sum(round(r["net"], 2) >= 2000 for r in daily),
            fills=sum(r["fills"] for r in daily),
            evaluated=len(decisions),
            matched=sum(r["source_id"] is not None for r in decisions),
            directional=sum(r["sign"] != 0 for r in decisions),
            calibrated=sum(r["forecast_bps"] is not None for r in decisions),
            blocked=sum(not r["allowed"] for r in decisions),
        ),
        daily,
        decisions,
    )


def diagnostic(path, source):
    data = json.loads(path.read_bytes())["payload"]["bars"]
    day = instant(next(iter(data.values()))[0]["t"]).astimezone(NY).date().isoformat()
    previous = [
        d
        for d in json.loads((source / "calendar.json").read_bytes())["days"]
        if d < day
    ][-14:]
    if len(previous) != 14:
        raise ValueError("Fourteen previous sessions are required")
    from statistics import median

    bars = {
        s: slots([[b[k] for k in ("t", "o", "h", "l", "c", "v")] for b in data[s]], day)
        for s in COMMON
    }
    if any(set(series) != set(range(78)) for series in bars.values()):
        raise ValueError("Diagnostic session requires complete raw bars")

    def turnover(series):
        return sum(series[i][3] * series[i][4] for i in range(3))

    past = defaultdict(list)
    for d in previous:
        with gzip.open(source / "sessions" / (d + ".json.gz"), "rt") as f:
            raw = json.load(f)["bars"]
        for s in COMMON:
            past[s].append(turnover(slots(raw[s], d)))
    return day, (bars, {s: turnover(bars[s]) / median(past[s]) for s in COMMON})


def run(args):
    with gzip.open(args.tones, "rt") as f:
        rows = [json.loads(line) for line in f]
    score_path = args.score_receipt or args.tones.with_name("score_receipt.json")
    receipt = json.loads(score_path.read_bytes())
    tone_hash = hashlib.sha256(args.tones.read_bytes()).hexdigest()
    if receipt["output_sha256"] != tone_hash:
        raise ValueError("Score file differs from the inference receipt")
    for row in rows:
        row.setdefault("scored_at", receipt["scored_at"])
        if instant(row["scored_at"]) < instant(row["actual_received_at"]):
            raise ValueError("Inference predates observation of the article version")
    with gzip.open(args.market, "rt") as f:
        spy = json.load(f)
    tapes, _ = load_history(
        args.history, WINDOWS["development"][0], WINDOWS["evaluation"][1]
    )
    windows = dict(WINDOWS)
    if args.diagnostic_session:
        today, tape = diagnostic(args.diagnostic_session, args.history)
        tapes[today] = tape
        windows["diagnostic"] = (today, today)
    if set(tapes) - set(spy):
        raise ValueError("Missing benchmark sessions")
    args.output.mkdir(parents=True, exist_ok=False, mode=0o700)
    summaries = {}
    metrics = {}
    for clock, delay in [("vendor", 5), ("vendor", 15), ("received", 5)]:
        history = ToneHistory(rows, delay, clock)
        labels = label_events(history, tapes, spy)
        for win, (first, last) in windows.items():
            dates = sorted(d for d in tapes if first <= d <= last)
            events = [r for r in labels if first <= r["day"] <= last]
            name = f"{win}_{clock}_{delay}m"
            metrics[name] = dict(
                events=len(events),
                by_symbol=dict(Counter(r["symbol"] for r in events)),
                signed_mean_excess_bps=mean(
                    10000 * r["sign"] * r["excess"] for r in events
                )
                if events
                else None,
                sign_hits=sum(r["sign"] * r["excess"] > 0 for r in events),
            )
            with gzip.open(args.output / (name + "_labels.jsonl.gz"), "wt") as f:
                for row in events:
                    f.write(json.dumps(row) + "\n")
            for cost in (2, 5):
                for arm in ARMS:
                    key = f"{name}_{cost}bps_{arm}"
                    sums, daily, actions = replay(
                        dates,
                        tapes,
                        history,
                        labels,
                        arm,
                        cost,
                        args.diagnostic_equity if win == "diagnostic" else 50000.0,
                    )
                    summaries[key] = sums
                    with gzip.open(args.output / (key + ".json.gz"), "wt") as f:
                        json.dump(
                            dict(daily=daily, decisions=actions), f, allow_nan=False
                        )
    (args.output / "summary.json").write_text(
        json.dumps(summaries, indent=2, allow_nan=False)
    )
    (args.output / "label_diagnostics.json").write_text(
        json.dumps(metrics, indent=2, allow_nan=False)
    )
    (args.output / "run_receipt.json").write_text(
        json.dumps(
            {
                "completed_at": datetime.now(timezone.utc).isoformat(),
                "score_sha256": tone_hash,
                "batch_scored_at": receipt["scored_at"],
                "model_sha256": receipt["model"]["model_sha256"],
                "benchmark_sha256": hashlib.sha256(
                    args.market.read_bytes()
                ).hexdigest(),
                "source_sha256": hashlib.sha256(
                    Path(__file__).read_bytes()
                ).hexdigest(),
                "clock_note": "Vendor update plus delay is a retrospective availability assumption; received uses actual article and inference receipts.",
                "windows": windows,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("history", "tones", "market", "output"):
        p.add_argument("--" + k, required=True, type=Path)
    p.add_argument("--diagnostic-session", type=Path)
    p.add_argument("--score-receipt", type=Path)
    p.add_argument("--diagnostic-equity", type=float, default=46977.15)
    run(p.parse_args())
