"""Read-only ranking of timely issuer disclosures with a liquid price reaction."""

from datetime import datetime, timedelta

from .opportunity_rotation import PANEL, trailing_market_metrics


def rank_issuers(bars, spy, slot, opening, closing, decision_at, by_symbol, coverage):
    step = timedelta(minutes=5)
    bar_start = opening + slot * step
    if decision_at.tzinfo is None or bar_start + step > decision_at:
        raise ValueError("Decision must follow its last completed bar")
    if decision_at.date() != opening.date() or bar_start >= closing or slot < 5:
        raise ValueError("Require six completed in-session bars on the decision date")
    timely = decision_at - (bar_start + step) <= step
    measures = {s: trailing_market_metrics(bars.get(s, {}), slot) for s in PANEL}
    market = trailing_market_metrics(spy, slot)
    liquid = sorted(
        (s for s in PANEL if measures[s]), key=lambda s: (-measures[s][0], s)
    )
    ranks = {s: i + 1 for i, s in enumerate(liquid)}
    complete = len(liquid) == len(PANEL) and market is not None and market[0] > 0
    rows = []
    for s in PANEL:
        price = bars.get(s, {}).get(slot)
        reasons = []
        side = None
        metrics = measures[s]
        turnover = metrics[0] if metrics is not None else None
        excess = early = late = None
        if not complete:
            reasons.append("incomplete_market_panel")
        if price is None or price[3] < 5:
            reasons.append("missing_price" if price is None else "price_below_5")
        if not metrics or market is None:
            reasons.append("missing_price_window")
        else:
            if ranks[s] > 12 or turnover < 10_000_000:
                reasons.append("insufficient_liquidity")
            excess = metrics[3] - market[3]
            early, late = metrics[1] - market[1], metrics[2] - market[2]
            side = 1 if metrics[3] > 0 else -1 if metrics[3] < 0 else 0
            if side * excess + 1e-12 < 0.005 or side * early <= 0 or side * late <= 0:
                reasons.append("relative_price_not_confirmed")
        next_open = opening + (((decision_at - opening) // step) + 1) * step
        if next_open >= closing - step:
            reasons.append("session_entry_window_ended")
        price_ok = not reasons
        articles = []
        for version in by_symbol.get(s, ()):
            received = datetime.fromisoformat(version["received_at"])
            classified = version["classified_at"]
            if (
                received.tzinfo is None
                or classified.tzinfo is None
                or classified < received
            ):
                raise ValueError("Invalid issuer receipt or classification time")
            if received <= decision_at and classified <= decision_at:
                articles.append(version)
        facts = [v for v in articles if v["eligible"]]
        signed = [v for v in facts if v["direction"] in (-1, 1)]
        post_bar_aligned = False
        if price_ok:
            candle, market_candle = bars[s][slot], spy[slot]
            move = candle[3] / candle[0] - 1
            benchmark_move = market_candle[3] / market_candle[0] - 1
            post_bar_aligned = side * move > 0 and side * (move - benchmark_move) > 0
        if not coverage["complete_captures"] and not articles:
            reasons.append("news_capture_unavailable_by_decision")
        elif not articles:
            reasons.append("no_recent_tagged_article_in_capture")
        elif not facts:
            reasons.append("no_confirmed_issuer_action")
        elif not signed:
            reasons.append("issuer_action_without_signed_comparison")
        elif len({v["direction"] for v in signed}) > 1:
            reasons.append("conflicting_issuer_directions")
        elif signed[0]["direction"] != side:
            reasons.append("issuer_price_direction_conflict")
        else:
            # A completed five-minute price observation must follow the actual classification.
            supporting = [v for v in signed if v["classified_at"] <= bar_start]
            if not supporting:
                reasons.append("awaiting_post_classification_bar")
            elif not post_bar_aligned:
                reasons.append("post_classification_return_not_confirmed")
        eligible = not reasons
        unsigned = [v for v in facts if v["direction"] == 0]
        observed_events = [v for v in unsigned if v["classified_at"] <= bar_start]
        price_confirmed_event = bool(
            post_bar_aligned
            and observed_events
            and not any(v["direction"] != side for v in signed)
        )
        delayed_signed = eligible and not timely
        delayed_event = price_confirmed_event and not timely
        if not timely:
            reasons.append("consolidated_price_older_than_five_minutes")
        rows.append(
            {
                "symbol": s,
                "eligible": eligible and timely,
                "delayed_signed_observation": delayed_signed,
                "delayed_event_observation": delayed_event,
                "direction": {1: "long", -1: "short"}.get(side),
                "price": price[3] if price else None,
                "liquidity_rank": ranks.get(s),
                "turnover_30m": turnover,
                "excess_30m": excess,
                "first_15m_excess": early,
                "last_15m_excess": late,
                "tagged_articles": len(articles),
                "issuer_actions": len(facts),
                "signed_articles": len(signed),
                "reasons": reasons,
                "price_confirmed_event": price_confirmed_event and timely,
                "news": [
                    {
                        "id": v["id"],
                        "source": v.get("source"),
                        "version": v.get("version"),
                        "event_type": v["event_type"],
                        "direction": v["direction"],
                        "received_at": v["received_at"],
                        "classified_at": v["classified_at"].isoformat(),
                    }
                    for v in facts
                ],
            }
        )
    rows.sort(
        key=lambda r: (not r["eligible"], -abs(r["excess_30m"] or 0), r["symbol"])
    )
    return {
        "kind": "issuer_news_price_watchlist",
        "decision_at": decision_at.isoformat(),
        "market_data_through": (bar_start + step).isoformat(),
        "session_close": closing.isoformat(),
        "panel_complete": complete,
        "price_timeliness": "current" if timely else "delayed",
        "maximum_timely_age_seconds": step.total_seconds(),
        "delayed_signed_observations": [
            r["symbol"] for r in rows if r["delayed_signed_observation"]
        ],
        "delayed_event_observations": [
            r["symbol"] for r in rows if r["delayed_event_observation"]
        ],
        "news_coverage": coverage,
        "candidates": [r["symbol"] for r in rows if r["eligible"]],
        "price_confirmed_event_watch": [
            r["symbol"] for r in rows if r["price_confirmed_event"]
        ],
        "universe_size": len(PANEL),
        "rows": rows,
    }
