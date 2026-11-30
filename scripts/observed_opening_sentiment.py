"""Compare the opening strategy with a separate ledger using locally observed 610 scores."""

from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import re

if __package__:
    from .research_opening_sentiment import COMMON, direction, instant, market_open
else:
    from research_opening_sentiment import COMMON, direction, instant, market_open
from app.research.opening_press import run_opening_press_day

PINNED_MODEL_SHA = "56cd19c7068ca5670c326816845bb7d7edda508b68a228697a1460d0e821ce76"


def load_observations(directory):
    directory = Path(directory)
    manifest = (directory / "pipeline.json").read_bytes()
    if sha256(manifest).hexdigest() != directory.name:
        raise ValueError("Pipeline manifest does not match the selected directory")
    if json.loads(manifest)["model"]["model_sha256"] != PINNED_MODEL_SHA:
        raise ValueError("Unrecognized FinBERT model")
    versions = []
    processed = set()
    for path in sorted(directory.glob("*.json")):
        if path.name == "pipeline.json":
            continue
        row = json.loads(path.read_bytes())
        if not re.fullmatch(r"[0-9a-f]{64}", path.stem) or (
            row["version_sha256"] != path.stem
            or row["pipeline_sha256"] != directory.name
            or row["model_sha256"] != PINNED_MODEL_SHA
        ):
            raise ValueError("Score file does not match its version, pipeline or model")
        processed.add(path.stem)
        if row.get("reason") == "invalid_vendor_clock":
            continue
        received, reviewed, published, updated = map(
            instant,
            (
                row["actual_received_at"],
                row["reviewed_at"],
                row["created_at"],
                row["updated_at"],
            ),
        )
        if not published <= updated <= received <= reviewed:
            raise ValueError("Inconsistent source or review timestamps")
        if row["status"] == "scored":
            if not received <= instant(row["scored_at"]) <= reviewed:
                raise ValueError("Score is outside the receipt-to-review interval")
        elif row["status"] != "excluded":
            raise ValueError("Unknown article review status")
        versions.append(
            dict(
                row,
                received=received,
                reviewed=reviewed,
                published=published,
                updated=updated,
            )
        )
    # Capture persists versions before scoring. A worker may still be classifying
    # a revision, or may have stopped after the HTTP page was archived.
    if directory.parent.name == "scores":
        for path in (directory.parent.parent / "versions").glob("*.json"):
            if path.stem in processed:
                continue
            version = json.loads(path.read_bytes())
            if path.stem != version["version_sha256"]:
                raise ValueError("Raw version identifier differs from its filename")
            raw = version["article"]
            received, updated = (
                instant(version["actual_received_at"]),
                instant(raw["updated_at"]),
            )
            if instant(raw["created_at"]) <= updated <= received:
                versions.append(
                    dict(
                        id=str(raw["id"]),
                        version_sha256=path.stem,
                        symbols=raw["symbols"],
                        received=received,
                        updated=updated,
                        reviewed=None,
                    )
                )
    return versions


def observed_decision(versions, symbol, at):
    # A received revision retires the old version immediately, even while classification is pending.
    latest = {}
    for row in versions:
        if row["received"] > at:
            continue
        rank = row["updated"], row["received"], row["version_sha256"]
        if row["id"] not in latest or rank > latest[row["id"]][0]:
            latest[row["id"]] = (rank, row)
    relevant = [
        row
        for _, row in latest.values()
        if symbol in row["symbols"]
        and row["reviewed"] is not None
        and row["reviewed"] <= at
        and at - timedelta(hours=4) <= row["published"] <= at
    ]
    relevant.sort(key=lambda row: (row["updated"], row["published"], row["id"]))
    flagged = [
        {
            "id": row["id"],
            "event_status": row["event_status_by_symbol"][symbol],
            "reviewed_at": row["reviewed_at"],
        }
        for row in relevant
        if row["event_status_by_symbol"].get(symbol)
    ]
    article = next(
        (
            row
            for row in reversed(relevant)
            if row["status"] == "scored" and row["symbol"] == symbol
        ),
        None,
    )
    sign = direction(article) if article else 0
    status = article["event_status_by_symbol"].get(symbol) if article else None
    return {
        "source_id": article["id"] if article else None,
        "source_version": article["version_sha256"] if article else None,
        "received_at": article["actual_received_at"] if article else None,
        "scored_at": article["scored_at"] if article else None,
        "reviewed_at": article["reviewed_at"] if article else None,
        "tone_score": article["score"] if article else None,
        "source_state": "scored" if article else "no_eligible_observed_score",
        "tone_sign": sign,
        "status_on_scored_article": status,
        "review_events": flagged,
        "effective_tone": 0 if status else sign,
    }


def observed_shadow(
    score_dir, day, bars, ratios, terminal, equity, bps, press_mode, exit_mode, *, session_exit_slot=77
):
    versions = load_observations(score_dir)
    signals = []
    first = market_open(day.isoformat())

    def filter_action(symbol, side, sleeve, slot):
        at = first + timedelta(minutes=5 * (slot + 1))
        assessment = observed_decision(versions, symbol, at)
        permitted = side * assessment["effective_tone"] >= 0
        signals.append(
            dict(
                at=at.isoformat(),
                symbol=symbol,
                side=side,
                sleeve=sleeve,
                allowed_in_shadow=permitted,
                **assessment,
            )
        )
        return permitted

    result = run_opening_press_day(
        bars,
        ratios,
        equity=equity,
        cost_bps=bps,
        as_of_slot=terminal,
        session_exit_slot=session_exit_slot,
        press_mode=press_mode,
        exit_mode=exit_mode,
        allow_opening_action=filter_action,
    )
    cutoff = first + timedelta(minutes=5 * (terminal + 1))
    at_cutoff = {
        symbol: observed_decision(versions, symbol, cutoff) for symbol in sorted(COMMON)
    }
    return dict(
        state=result["state"],
        model_sha256=PINNED_MODEL_SHA,
        pipeline=Path(score_dir).name,
        cutoff=cutoff.isoformat(),
        latest_by_symbol_at_cutoff=at_cutoff,
        mode="observed_tone_veto_shadow",
        decisions=signals,
        net_pnl=result["net_pnl"],
        fills=result["events"],
        positions=result["positions"],
        pending=result["pending"],
        coverage="Missing records do not establish that no news existed.",
    )
