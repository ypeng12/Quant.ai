"""Point-in-time issuer-event direction for the failed-relative-move replay."""

from collections import Counter, defaultdict
from datetime import timedelta
import gzip
import json
from pathlib import Path

if __package__:
    from . import research_catalyst_intraday as source
    from . import observed_opening_sentiment as observed
    from .research_opening_sentiment import COMMON, ToneHistory, instant, market_open
else:
    import research_catalyst_intraday as source
    import observed_opening_sentiment as observed
    from research_opening_sentiment import COMMON, ToneHistory, instant, market_open


ARCHIVE = Path(__file__).resolve().parents[1] / ".local_backups"
CLASSIFICATIONS = ARCHIVE / "quant-catalyst-intraday-20261120/verified_replay"
FRIDAY = ARCHIVE / "quant-opportunity-20261120/concentration/observer_1600.json"
TONE = ARCHIVE / "quant-sentiment-overlay-20261120"


def _headline_directions(sessions):
    score_dir = TONE / "single_inference/sources/news"
    tone_file = score_dir / "scored.jsonl.gz"
    receipt = source.read(score_dir / "score_receipt.json")
    if source.digest(tone_file) != receipt["output_sha256"]:
        raise ValueError("FinBERT scores differ from the single-inference receipt")
    with gzip.open(tone_file, "rt") as stream:
        rows = [json.loads(line) for line in stream]
    if any(instant(r["scored_at"]) < instant(r["actual_received_at"]) for r in rows):
        raise ValueError("Headline inference precedes receipt")
    if len({str(r["id"]) for r in rows}) != len(rows):
        raise ValueError("This archived tone replay expects one version per article")
    history = ToneHistory(rows, 5, "vendor")
    # Each retrospective article was received/scored after the final historical close.
    # The separately captured (forward) observer can have timely versions on Friday.
    if rows and sessions:
        cutoff = market_open(sessions[-1]) + timedelta(hours=6, minutes=30)
        if any(max(instant(r["actual_received_at"]), instant(r["scored_at"])) <= cutoff for r in rows):
            raise ValueError("Unexpected timely historical scoring; reconcile with forward versions")
    forward_receipt = TONE / "observed_at_close_final.json"
    manifest = source.read(forward_receipt)["financial_sentiment"]
    version_dir = ARCHIVE / "opening-sentiment-forward/scores" / manifest["pipeline"]
    forward = observed.load_observations(version_dir)
    source_info = {
        "single_inference_sha256": receipt["output_sha256"], "single_inference_headlines": len(rows),
        "source_counts": dict(Counter(r["source"] for r in rows)),
        "forward_observer_sha256": source.digest(forward_receipt), "forward_pipeline": manifest["pipeline"],
        "forward_version_sha256": {p.name: source.digest(p) for p in sorted(version_dir.glob("*.json"))},
        "forward_raw_version_sha256": {p.name: source.digest(p) for p in sorted((version_dir.parent.parent / "versions").glob("*.json"))},
        "method": "Existing issuer-led single-article FinBERT scores. Latest qualified article per ticker in past four hours, including neutral replacements. Use raw tone_sign, not price direction. Opposite sign requires abs(score) >= .35 and nonneutral class greater than neutral.",
    }
    earliest_tone = min(instant(r["created_at"]).astimezone(source.NY).date().isoformat() for r in rows)
    earliest_seen = min((r["received"].astimezone(source.NY).date().isoformat() for r in forward), default="9999-12-31")
    daily = {}
    sides = {}
    for clock in ("tone_proxy", "tone_observed"):
        sides[clock] = {}
        by_day = {}
        for day in sessions:
            active = {}
            ids = {}
            days_start = earliest_tone if clock == "tone_proxy" else earliest_seen
            if day >= days_start:
                opening = market_open(day)
                for slot in range(77):
                    at = opening + timedelta(minutes=5 * (slot + 1))
                    for symbol in COMMON:
                        if clock == "tone_observed":
                            rec = observed.observed_decision(forward, symbol, at)
                            ident, sign = rec["source_id"], rec["tone_sign"]
                        else:
                            row = history.latest(symbol, at)
                            ident, sign = (row["id"], row["sign"]) if row else (None, 0)
                        if ident is not None:
                            ids[symbol, str(ident)] = sign
                        if sign:
                            active[symbol, slot] = sign
            by_day[day] = {
                "available_headlines": len(ids), "directional_headlines": sum(v != 0 for v in ids.values()),
                "bullish_symbol_closes": sum(v == 1 for v in active.values()),
                "bearish_symbol_closes": sum(v == -1 for v in active.values()),
                "directional_symbol_closes": len(active),
            }
            sides[clock][day] = active
        daily[clock] = {
            "days_with_events": sum(v["available_headlines"] > 0 for v in by_day.values()),
            "days_with_explicit_direction": sum(v["directional_symbol_closes"] > 0 for v in by_day.values()),
            "totals": {k: sum(v[k] for v in by_day.values()) for k in (
                "available_headlines", "directional_headlines", "bullish_symbol_closes",
                "bearish_symbol_closes", "directional_symbol_closes")},
            "daily": by_day,
        }
    return sides, daily, source_info


def event_sides(events):
    """Resolve the active explicit directions at each decision close (slot + 1)."""
    by_close = defaultdict(set)
    for event in events:
        side = event["direction"]
        if side == 0:
            continue
        if side not in (-1, 1):
            raise ValueError("Invalid issuer-event direction")
        # Require the existing catalyst strategy's 10 minutes from availability.
        first_boundary = event["available_slot"] + 2
        final_boundary = min(77, event["expires_slot"], event.get("cancel_slot", 78) - 1)
        for boundary in range(first_boundary, final_boundary + 1):
            by_close[event["symbol"], boundary - 1].add(side)
    return {key: next(iter(directions)) for key, directions in by_close.items()
            if len(directions) == 1}


def build_confirmations(days):
    """Return a signed-position confirmation predicate and its source/coverage receipt."""
    sessions = tuple(sorted(set(days)))
    path = CLASSIFICATIONS / "classification.json.gz"
    expected = source.read(CLASSIFICATIONS / "receipt.json")["output_sha256"][path.name]
    if source.digest(path) != expected:
        raise ValueError("Issuer classifications differ from the archived receipt")
    releases = source.read(path)
    aligned = {clock: source.align_events(releases, sessions, clock)
               for clock in ("observed", "vendor_proxy")}
    friday = "2026-11-20"
    coverage = {"classification_sha256": expected, "classification_rows": len(releases),
                "archive_earliest_published": min(r["published"] for r in releases),
                "earlier_sessions_without_news_archive": sum(d < "2026-04-29" for d in sessions)}
    if friday in sessions:
        report = source.read(FRIDAY)
        cut = report["cutoff"]
        account = report["catalyst_intraday"]
        if cut != friday + "T16:00:00-05:00" or account["state"] != "complete":
            raise ValueError("Expected a complete Friday observed issuer ledger")
        # The original observed account includes actual first receipt and first
        # completed classification; the historical batch studied earlier arrived later.
        if aligned["observed"][friday]:
            raise ValueError("Unexpected overlap between observed news sources")
        aligned["observed"][friday] = account["eligible_news_versions"]
        coverage["friday_observation_sha256"] = source.digest(FRIDAY)
    sides = {}
    for clock, by_day in aligned.items():
        sides[clock] = {day: event_sides(events) for day, events in by_day.items()}
        daily = {}
        for day, events in by_day.items():
            resolved = sides[clock][day]
            counts = Counter(e["direction"] for e in events)
            daily[day] = {"eligible_events": len(events), "bullish_events": counts[1],
                          "bearish_events": counts[-1], "unsigned_events": counts[0],
                          "directional_symbol_closes": len(resolved)}
        coverage[clock] = {
            "days_with_events": sum(v["eligible_events"] > 0 for v in daily.values()),
            "days_with_explicit_direction": sum(v["directional_symbol_closes"] > 0 for v in daily.values()),
            "totals": {k: sum(v[k] for v in daily.values()) for k in (
                "eligible_events", "bullish_events", "bearish_events", "unsigned_events",
                "directional_symbol_closes")},
            "daily": daily,
        }

    tone_sides, tone_daily, tone_source = _headline_directions(sessions)
    sides.update(tone_sides)
    coverage.update(tone_daily, tone_source=tone_source)

    def confirm(clock, day, symbol, slot, side):
        if side not in (-1, 1):
            raise ValueError("Position direction must be -1 or +1")
        return sides[clock][day].get((symbol, slot)) == -side

    return confirm, coverage
