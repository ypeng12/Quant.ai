"""Read-only daily P&L view for a registered issuer-watchlist policy, including unobserved trading days."""

import argparse
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import exchange_calendars as xcals

DEFAULT = (
    Path.home()
    / "Library/Application Support/QuantAI/issuer-watchlist/archive/forward_ledger"
)
NY = ZoneInfo("America/New_York")


def daily_rows(root, through, now):
    registration = json.loads((root / "registration.json").read_bytes())
    start = datetime.fromisoformat(registration["registered_at"]).astimezone(NY).date()
    if through < start or through > now.astimezone(NY).date():
        raise ValueError("Select a date from registration through the current session")
    calendar = xcals.get_calendar("XNYS")
    rows = []
    for market_day in calendar.sessions_in_range(start, through):
        day = market_day.date().isoformat()
        directory = root / day
        closed = directory / "close.json"
        if closed.is_file():
            book = json.loads(closed.read_bytes())
            intent = book["intent"] or {}
            accounts = book["observed_window_accounts"] or {}
            rows.append(
                {
                    "session": day,
                    "status": book["state"],
                    "coverage": book["coverage"],
                    "scans_observed": book["observed_scan_count"],
                    "scans_expected": book["expected_scan_count"],
                    "symbol": intent.get("symbol"),
                    "feed": intent.get("feed"),
                    "full_session_net_pnl": book["full_session_net_pnl"],
                    "observed_window_net_pnl": {
                        str(bps): accounts.get(str(bps), {}).get("net_pnl")
                        for bps in (5, 15)
                    },
                }
            )
            continue
        close = calendar.session_close(market_day).to_pydatetime()
        scans = len(list(directory.glob("scan-*.json")))
        state = (
            "awaiting_scheduled_close"
            if now < close + timedelta(minutes=20)
            else "missing_close_receipt"
        )
        rows.append(
            {
                "session": day,
                "status": state,
                "coverage": "not_yet_verified",
                "scans_observed": scans,
                "scans_expected": None,
                "symbol": None,
                "feed": None,
                "full_session_net_pnl": {"5": None, "15": None},
                "observed_window_net_pnl": {"5": None, "15": None},
            }
        )
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DEFAULT)
    parser.add_argument(
        "--policy", help="Registered policy SHA-256 (default: most recently registered)"
    )
    parser.add_argument("--through", type=date.fromisoformat)
    options = parser.parse_args()
    if options.policy:
        if len(options.policy) != 64 or any(
            c not in "0123456789abcdef" for c in options.policy
        ):
            parser.error("Invalid policy SHA-256")
        selected = options.archive / options.policy
    else:
        records = list(options.archive.glob("*/registration.json"))
        if not records:
            parser.error("No registered forward watchlist ledger")
        selected = max(
            records, key=lambda p: json.loads(p.read_bytes())["registered_at"]
        ).parent
    current = datetime.now(UTC)
    output = daily_rows(
        selected, options.through or current.astimezone(NY).date(), current
    )
    result = {
        "kind": "forward_watchlist_simulation",
        "policy_sha256": selected.name,
        "currency": "USD",
        "daily_starting_equity": 50000,
        "cost_bps_per_side": [5, 15],
        "rows": output,
    }
    if not options.policy:
        prior = []
        for path in sorted(options.archive.glob("*/registration.json")):
            if path.parent == selected:
                continue
            days = sorted(p.name for p in path.parent.glob("????-??-??") if p.is_dir())
            through = options.through or current.astimezone(NY).date()
            start = (
                datetime.fromisoformat(json.loads(path.read_bytes())["registered_at"])
                .astimezone(NY)
                .date()
            )
            if not days or through < start:
                continue
            through = min(through, date.fromisoformat(days[-1]))
            pending = [d for d in days if not (path.parent / d / "close.json").exists()]
            prior.append(
                {
                    "policy_sha256": path.parent.name,
                    "status": "retired"
                    if (path.parent / "retired.json").exists()
                    else "prior",
                    "unsealed_recorded_sessions": pending,
                    "isolated_terms": (
                        path.parent / "settlement_unavailable.json"
                    ).exists(),
                    "rows": daily_rows(path.parent, through, current),
                }
            )
        result["prior_policies"] = prior
    print(json.dumps(result, indent=2))
