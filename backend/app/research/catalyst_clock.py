"""Map observed article versions to eligible five-minute decision boundaries."""

from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from math import ceil, floor
from zoneinfo import ZoneInfo

FIVE_MINUTES = timedelta(minutes=5)
NY = ZoneInfo("America/New_York")


def clock(value):
    if not isinstance(value, str):
        raise ValueError("A timezone-aware source clock is required")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("A timezone-aware source clock is required")
    return stamp.astimezone(timezone.utc)


def session_catalysts(versions, session, as_of_slot, session_exit_slot=77):
    """Retire a superseded article at receipt even if its replacement is unclassified."""
    opening = datetime.combine(session, time(9, 30), NY)
    cutoff = opening + FIVE_MINUTES * (as_of_slot + 1)
    groups = defaultdict(list)
    for version in versions:
        received = clock(version["actual_received_at"])
        if received > cutoff:
            continue
        published = clock(version["created_at"])
        updated = clock(version["updated_at"])
        classified = (
            clock(version["classified_at"]) if version.get("classified_at") else None
        )
        if not published <= updated <= received or (
            classified is not None and classified < received
        ):
            raise ValueError(
                "Invalid publication, revision, receipt or classification clock"
            )
        groups[version["id"]].append(
            (
                received,
                updated,
                version["version_sha256"],
                published,
                classified,
                version["headline_hash"],
                version.get("assessments") or {},
            )
        )

    events = []
    for ident, versions_for_article in groups.items():
        current = None
        active = []
        for (
            received,
            updated,
            key,
            published,
            classified,
            headline_hash,
            assessments,
        ) in sorted(versions_for_article, key=lambda row: row[:3]):
            # A late delivery of an older vendor revision cannot restore it.
            if current is not None and updated < current:
                continue
            current = updated
            for event in active:
                event["cancel_slot"] = max(0, ceil((received - opening) / FIVE_MINUTES))
            active = []
            if classified is None or classified > cutoff:
                continue
            start = max(0, ceil((classified - opening) / FIVE_MINUTES))
            expiry = floor((published + timedelta(hours=4) - opening) / FIVE_MINUTES)
            if classified.astimezone(NY).date() != session or start + 2 > min(
                session_exit_slot - 1, expiry
            ):
                continue
            for symbol, assessment in sorted(assessments.items()):
                if assessment["eligible"]:
                    event = dict(
                        id=ident,
                        symbol=symbol,
                        available_slot=start,
                        expires_slot=expiry,
                        direction=assessment["direction"],
                        event_type=assessment["event_type"],
                        version_sha256=key,
                    )
                    events.append((classified, headline_hash, event))
                    active.append(event)
    seen_titles = set()
    selected = []
    for _, title, event in sorted(
        events, key=lambda candidate: (candidate[0], candidate[2]["id"])
    ):
        if event["available_slot"] + 2 >= event.get("cancel_slot", session_exit_slot + 1):
            continue
        identity = event["symbol"], title
        if identity not in seen_titles:
            seen_titles.add(identity)
            selected.append(event)
    return selected


def evaluate_observed_session(
    bars,
    ratios,
    benchmark,
    versions,
    session,
    *,
    equity,
    cost_bps,
    as_of_slot,
    compare_concentration=False,
    session_exit_slot=77,
):
    """Compare both capital policies on the same causal disclosure and price inputs."""
    from .catalyst_intraday import run_catalyst_day
    from .catalyst_reentry import run_catalyst_reentry_day

    events = session_catalysts(versions, session, as_of_slot, session_exit_slot)
    args = bars, ratios, benchmark, events
    kwargs = dict(equity=equity, cost_bps=cost_bps, as_of_slot=as_of_slot,
                  session_exit_slot=session_exit_slot)
    first = run_catalyst_day(*args, **kwargs)
    released = run_catalyst_reentry_day(*args, **kwargs)
    result = {
        **released,
        "eligible_news_versions": events,
        "event_priority_comparison": {
            k: first[k]
            for k in (
                "state",
                "strategy_id",
                "net_pnl",
                "ending_equity",
                "events",
                "pending",
                "positions",
            )
        },
    }
    if compare_concentration:
        from .relative_strength_sizing import relative_strength_entry_attribution, run_concentrated_day

        if released["net_pnl"] is None:
            comparison = dict(
                state="waiting_for_first_close"
                if as_of_slot < 0
                else released["state"],
                reason=None if as_of_slot < 0 else released.get("reason"),
                net_pnl=None,
                positions={},
                pending=[],
                fills=[],
                offers=[],
            )
        else:
            comparison = run_concentrated_day(
                *args, **kwargs, source="sentiment", mode="selective"
            )
        result["strength_concentration"] = dict(
            comparison, strategy_id="relative_strength_concentration_v1",
            relative_strength_entries_only=relative_strength_entry_attribution(
                comparison, bars, equity=equity, as_of_slot=as_of_slot
            ),
        )
    return result
