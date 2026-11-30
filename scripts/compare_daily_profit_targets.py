"""Compare absolute daily dollar targets across the archived Quant.ai replay curves."""
import argparse
from datetime import date
import json
import math
from pathlib import Path


DEFAULT_COMPARISON = (
    Path(__file__).resolve().parents[1] / "reports" / "financial_sentiment_strategy_comparison.json"
)


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("Expected a finite numeric value")
    return float(value)


def compare(report, targets):
    targets = sorted(set(number(target) for target in targets))
    if not targets or targets[0] <= 0:
        raise ValueError("Daily dollar targets must be positive")
    if report["currency"] != "USD":
        raise ValueError("The comparison must use USD")
    curves = report["curves"]
    days = [date.fromisoformat(row["date"]) for row in curves]
    if not days or days != sorted(set(days)) or len(days) != report["sessions"]:
        raise ValueError("Expected one chronological equity point per reported session")
    capital = number(report["starting_capital"])
    result = {}
    for model in report["models"]:
        key = model["id"]
        previous = capital
        daily = []
        for row in curves:
            equity = number(row[key])
            daily.append(equity - previous)
            previous = equity
        if abs(sum(daily) - number(model["net_pnl"])) > 0.01:
            raise ValueError(f"Daily changes do not reconcile to reported net P&L for {key}")
        best = max(daily)
        worst = min(daily)
        result[key] = {
            "total_net_usd": round(sum(daily), 2),
            "best_day": str(days[daily.index(best)]), "best_day_usd": round(best, 2),
            "worst_day": str(days[daily.index(worst)]), "worst_day_usd": round(worst, 2),
            "thresholds": [
                {"usd": target, "days_gain_at_least_target": sum(round(pnl, 2) >= target for pnl in daily),
                 "days_loss_at_least_target": sum(round(pnl, 2) <= -target for pnl in daily)}
                for target in targets
            ],
        }
    return {"evaluation_kind": report["evaluation_kind"], "sessions": len(days),
            "first": str(days[0]), "last": str(days[-1]), "starting_capital_usd": capital,
            "metric": "session closing equity less preceding closing equity, after replay costs",
            "models": result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--comparison", type=Path, default=DEFAULT_COMPARISON)
    parser.add_argument("--targets", type=float, nargs="+", default=[2000, 3000, 10000, 20000])
    args = parser.parse_args()
    print(json.dumps(compare(json.loads(args.comparison.read_text()), args.targets), indent=2))
