"""An integer-share research ledger for concentration on confirmed long or short entries."""

from collections import defaultdict
from math import floor, isfinite
from numbers import Real

from .catalyst_reentry import run_catalyst_reentry_day
from .session_clock import validate_session_cutoff
from .opening_press import run_opening_press_day

BASE = {"base", "catalyst_base"}
GROSS_LIMIT = 0.95
SINGLE_LIMIT = 0.70
EXTRA_BUDGET = 0.30
EXCESS_THRESHOLD = 0.01


def concentration_signal(stock_bars, spy_bars, slot, side):
    """Return decision-time returns from the last three closed bars, using two at 09:40."""
    first = max(0, slot - 2)
    if slot < 1:
        return None
    if any(i not in stock_bars or i not in spy_bars for i in range(first, slot + 1)):
        raise ValueError("Missing a completed bar in the concentration signal")
    stock_return = stock_bars[slot][3] / stock_bars[first][0] - 1
    spy_return = spy_bars[slot][3] / spy_bars[first][0] - 1
    excess = (stock_return - spy_return) * side
    return dict(
        stock_return=stock_return,
        spy_return=spy_return,
        signed_excess=excess,
        qualified=side * stock_return > 0 and excess >= EXCESS_THRESHOLD - 1e-12,
    )


def entry_key(fill):
    return fill["symbol"], fill["sleeve"], fill["signal_slot"]


def range_risk_per_share(stock, slot):
    """Use the broader completed opening/current range, plus a fixed round-trip reserve."""
    if slot < 1:
        return None
    windows = (range(min(2, slot) + 1), range(max(0, slot - 2), slot + 1))
    widths = []
    for indices in windows:
        if any(i not in stock for i in indices):
            return None
        highs = [stock[i][1] for i in indices]
        lows = [stock[i][2] for i in indices]
        if any(not isfinite(v) or v <= 0 for v in (*highs, *lows)):
            return None
        if any(lo > hi for lo, hi in zip(lows, highs)):
            return None
        widths.append(max(highs) - min(lows))
    close = stock[slot][3]
    return max(widths) + 0.003 * close if isfinite(close) and close > 0 else None


def range_budgeted_strength_entries(reference_fills, bars, spy, *, equity, cost_bps,
                                   as_of_slot=77, session_exit_slot=77):
    return allocate_fills(reference_fills, bars, spy, equity=equity, cost_bps=cost_bps,
                          as_of_slot=as_of_slot, session_exit_slot=session_exit_slot,
                          mode="selective", entry_filter="qualified", symbol_limit=SINGLE_LIMIT,
                          range_risk_budget=True)


def compare_issuer_capped_fills(reference_fills, bars, spy, *, equity, cost_bps,
                               activity_medians, headline_evidence, as_of_slot=77,
                               session_exit_slot=77):
    """Replay the same parent instructions through six separately funded cash books."""
    arms = (
        ("base", "capped", "all", None),
        ("relative_strength", "selective", "all", None),
        ("relative_strength_entries", "selective", "qualified", None),
        ("activity", "participation", "all", None),
        ("activity_and_tone", "participation", "all", headline_evidence),
        ("strict_610_entries", "participation", "confirmed_news", headline_evidence),
    )
    return {
        name: allocate_fills(reference_fills, bars, spy, equity=equity, cost_bps=cost_bps,
                             as_of_slot=as_of_slot, mode=mode, symbol_limit=SINGLE_LIMIT,
                             activity_medians=activity_medians, headline_evidence=cards,
                             entry_filter=entry_filter, session_exit_slot=session_exit_slot)
        for name, mode, entry_filter, cards in arms
    }


def relative_strength_entry_attribution(comparison, bars, *, equity, as_of_slot):
    """Keep complete funded lifecycles whose original selective base signal qualified."""
    result = dict(
        strategy_id="relative_strength_entries_only_v1",
        method="Completed simulated fills only. Original share counts are retained; unused cash is not reallocated.",
        state=comparison["state"], reason=comparison.get("reason"),
        ending_equity=None, net_pnl=None, cost=None, mark_slot=None,
        included_base_entries=None, skipped_base_entries=None, positions={}, fills=[],
    )
    if comparison["net_pnl"] is None:
        return result

    selection = {entry_key(o): o["selected"] for o in comparison["offers"]}
    # A held or skipped press inherits its own base decision until that press exits.
    open_legs = {}
    cash = equity
    cost = 0.0
    included = skipped = 0
    for fill in comparison["fills"]:
        if fill["slot"] > as_of_slot:
            continue
        symbol, sleeve, _ = entry_key(fill)
        leg = symbol, sleeve
        shares = fill["signed_shares"]
        if fill["action"] == "entry":
            if sleeve in BASE:
                keep = selection[entry_key(fill)]
                if keep:
                    included += 1
                else:
                    skipped += 1
            else:
                base = "catalyst_base" if sleeve == "catalyst_press" else "base"
                keep = bool(open_legs[symbol, base])
            open_legs[leg] = shares if keep else 0
        else:
            keep = bool(open_legs.pop(leg))
        if keep:
            cost += fill["cost"]
            cash -= shares * fill["price"] + fill["cost"]
            result["fills"].append(dict(
                symbol=symbol, sleeve=sleeve, slot=fill["slot"], signal_slot=fill["signal_slot"],
                action=fill["action"], signed_shares=shares, price=fill["price"],
                cost=fill["cost"], reason=fill.get("reason"),
            ))

    positions = {}
    marked_value = 0.0
    for (symbol, sleeve), shares in open_legs.items():
        if shares:
            positions[f"{symbol}:{sleeve}"] = shares
            marked_value += shares * bars[symbol][as_of_slot][3]
    ending_equity = cash + marked_value
    return dict(result, ending_equity=ending_equity, net_pnl=ending_equity - equity,
                cost=cost, mark_slot=as_of_slot, included_base_entries=included,
                skipped_base_entries=skipped, positions=positions)


def window_dollar_volume(bars, slot):
    """Sum close times volume on the two or three completed signal bars."""
    if slot < 1:
        return None
    total = 0.0
    for i in range(max(0, slot - 2), slot + 1):
        bar = bars.get(i)
        if bar is None or len(bar) < 5:
            return None
        close, volume = bar[3:5]
        if not all(isinstance(v, Real) and not isinstance(v, bool) and isfinite(v)
                   for v in (close, volume)):
            return None
        if close <= 0 or volume < 0:
            return None
        total += close * volume
    return total if isfinite(total) else None


def _boost_decision(stock, spy, symbol, slot, side, mode, medians, headlines, assigned=False):
    """Both the pending intent and the next-open fill use the same completed evidence."""
    missing_price_bar = mode == "participation" and any(
        i not in stock or i not in spy for i in range(max(0, slot - 2), slot + 1)
    )
    signal = None if missing_price_bar else concentration_signal(stock, spy, slot, side)
    qualified = bool(signal and signal["qualified"])
    decision = dict(selected=qualified, signed_excess=signal["signed_excess"] if signal else None)
    if mode != "participation":
        if mode == "capped":
            decision["selected"] = False
        elif mode == "uniform":
            decision["selected"] = signal is not None
        elif mode == "assigned":
            decision["selected"] = bool(assigned)
        return decision

    observed = window_dollar_volume(stock, slot)
    historical = medians.get((symbol, slot)) if medians is not None else None
    if (not isinstance(historical, Real) or isinstance(historical, bool)
            or not isfinite(historical) or historical <= 0):
        historical = None
    ratio = observed / historical if observed is not None and historical is not None else None
    if ratio is not None and not isfinite(ratio):
        ratio = None
    card = headlines.get((symbol, slot)) if headlines is not None else None
    sign = card.get("sign") if card and card.get("state") == "fresh" else 0
    if type(sign) is not int or sign not in (-1, 1):
        sign = 0

    if not qualified:
        reason = "price_unqualified"
    elif ratio is None:
        reason = "activity_unavailable"
    elif sign == -side:
        reason = "fresh_opposing_headline"
    elif sign == side:
        reason = "fresh_supporting_headline"
    elif ratio >= 1:
        reason = "activity_confirmed"
    else:
        reason = "low_activity"
    decision.update(
        selected=reason in ("fresh_supporting_headline", "activity_confirmed"),
        participation=dict(
            window_start_slot=max(0, slot - 2), window_end_slot=slot,
            current_dollar_volume=observed, historical_median=historical,
            volume_ratio=ratio, headline_evidence=card, reason=reason,
        ),
    )
    return decision


def allocate_fills(
    reference_fills,
    bars,
    spy,
    *,
    equity,
    cost_bps,
    as_of_slot=77,
    session_exit_slot=77,
    mode="selective",
    assignments=None,
    include_marks=True,
    activity_medians=None,
    headline_evidence=None,
    symbol_limit=None,
    entry_filter="all",
    range_risk_budget=False,
):
    """Process actual original fill instructions at their open from a shared cash balance.

    The reference engine controls the trigger, baseline quantity, and exit of each leg.
    Both original and extra shares are subject to the real shared ledger's capacity.
    In participation mode, medians must be frozen from the previous 14 full sessions;
    both optional mappings use (symbol, completed signal slot) as their key.
    """
    if mode not in {"capped", "selective", "uniform", "assigned", "participation"}:
        raise ValueError("Unrecognized concentration mode")
    if mode == "assigned" and assignments is None:
        raise ValueError("The assignment control requires explicit entry flags")
    if symbol_limit is not None and not 0 < symbol_limit <= GROSS_LIMIT:
        raise ValueError("Invalid single-issuer allocation limit")
    if entry_filter not in {"all", "qualified", "confirmed_news"}:
        raise ValueError("Unknown base entry filter")
    if entry_filter == "confirmed_news" and mode != "participation":
        raise ValueError("Confirmed news requires participation evidence")
    if not isfinite(equity) or equity <= 0 or not isfinite(cost_bps) or cost_bps < 0:
        raise ValueError("Positive equity and finite nonnegative costs are required")
    validate_session_cutoff(as_of_slot, session_exit_slot)
    by_slot = defaultdict(list)
    for fill in reference_fills:
        if fill["slot"] <= as_of_slot:
            if fill["signal_slot"] >= fill["slot"]:
                raise ValueError("A fill must follow a completed signal")
            by_slot[fill["slot"]].append(fill)
    lots = {}
    cash = equity
    ledger, marks, offers = [], [], []
    rate = cost_bps / 10000

    def values(slot, field):
        exposures = defaultdict(float)
        for (symbol, _), quantity in lots.items():
            if quantity:
                exposures[symbol] += quantity * bars[symbol][slot][field]
        return exposures

    for slot in range(as_of_slot + 1):
        for order in by_slot[slot]:
            symbol, sleeve, decision = entry_key(order)
            key = symbol, sleeve
            price = bars[symbol][slot][0]
            if not isfinite(price) or price <= 0 or abs(price - order["price"]) > 1e-8:
                raise ValueError(
                    "The reference fill price differs from the observed open"
                )
            boosted = 0
            if order["action"] == "entry":
                if key in lots or not order["signed_shares"]:
                    raise ValueError("Invalid reference entry")
                side = 1 if order["signed_shares"] > 0 else -1
                extra = 0
                offer = None
                admit = True
                if sleeve in BASE:
                    eligibility = _boost_decision(
                        bars[symbol], spy, symbol, decision, side, mode, activity_medians,
                        headline_evidence,
                        assigned=assignments.get(entry_key(order)) if mode == "assigned" else False,
                    )
                    if entry_filter == "qualified":
                        admit = eligibility["selected"]
                    elif entry_filter == "confirmed_news":
                        evidence = eligibility["participation"]
                        admit = (evidence["reason"] == "fresh_supporting_headline"
                                 and evidence["volume_ratio"] >= 1)
                    if eligibility["selected"] and admit:
                        # Submit next-open whole shares using the completed decision close.
                        extra = floor(EXTRA_BUDGET * equity / bars[symbol][decision][3])
                        extra = min(extra, floor(EXTRA_BUDGET * equity / price))
                    offer = dict(
                        symbol=symbol,
                        sleeve=sleeve,
                        signal_slot=decision,
                        slot=slot,
                        side=side,
                        **({"entry_admitted": admit} if entry_filter != "all" else {}),
                        **eligibility,
                    )
                exposure = values(slot, 0)
                wealth = cash + sum(exposure.values())
                gross = sum(map(abs, exposure.values()))
                room = (GROSS_LIMIT * wealth - gross) / (1 + GROSS_LIMIT * rate)
                if symbol_limit is not None:
                    issuer_value = exposure.get(symbol, 0.0)
                    if issuer_value * side < 0:
                        raise ValueError("Opposite open sleeves in a single issuer")
                    issuer_room = (symbol_limit * wealth - abs(issuer_value)) / (1 + symbol_limit * rate)
                    room = min(room, issuer_room)
                    # Fees shrink the post-fill equity used by every issuer's ceiling.
                    for other, value in exposure.items():
                        if other != symbol:
                            fee_room = wealth - abs(value) / symbol_limit
                            if rate:
                                room = min(room, fee_room / rate)
                            elif fee_room < 0:
                                room = 0
                budget = max(0, floor(max(0, room) / price))
                if range_risk_budget:
                    risk = range_risk_per_share(bars[symbol], decision)
                    max_shares = floor(0.01 * equity / risk) if risk else 0
                    current_shares = sum(q for (issuer, _), q in lots.items() if issuer == symbol)
                    budget = min(budget, max(0, max_shares - abs(current_shares)))
                    if offer is not None:
                        offer.update(range_risk_per_share=risk, max_issuer_shares=max_shares)
                wanted = abs(order["signed_shares"])
                funded_base = min(wanted, budget) if admit else 0
                boosted = min(extra, budget - funded_base)
                quantity = side * (funded_base + boosted)
                if sleeve not in BASE:
                    base_name = (
                        "catalyst_base" if sleeve == "catalyst_press" else "base"
                    )
                    if not lots.get((symbol, base_name)):
                        quantity = 0
                lots[key] = quantity
                if offer is not None:
                    offers.append(
                        dict(
                            offer,
                            boosted_shares=boosted,
                            boost_notional=boosted * price,
                        )
                    )
            elif order["action"] == "exit":
                quantity = -lots.pop(key)
            else:
                raise ValueError("Unknown reference order action")
            if not quantity:
                continue
            fee = abs(quantity) * price * rate
            cash -= quantity * price + fee
            current = values(slot, 0)
            wealth = cash + sum(current.values())
            gross = sum(map(abs, current.values()))
            # Price changes between fills may move the ratio past 95%; new orders cannot do so.
            if order["action"] == "entry" and gross > GROSS_LIMIT * wealth + 1e-6:
                raise ValueError("Funded entry exceeds the post-cost gross limit")
            if (symbol_limit is not None and order["action"] == "entry"
                    and any(abs(v) > symbol_limit * wealth + 1e-6 for v in current.values())):
                raise ValueError("Funded entry exceeds the post-cost single-issuer limit")
            ledger.append(
                dict(
                    order,
                    signed_shares=quantity,
                    cost=fee,
                    boosted_shares=boosted,
                    reference_shares=order["signed_shares"],
                    requested_signed_shares=side * (wanted + extra)
                    if order["action"] == "entry"
                    else quantity,
                    gross_at_fill=gross / wealth,
                    **({"largest_issuer_at_fill": max(map(abs, current.values()), default=0) / wealth}
                       if symbol_limit is not None else {}),
                )
            )
        if include_marks:
            current = values(slot, 3)
            wealth = cash + sum(current.values())
            marks.append(
                dict(
                    slot=slot,
                    equity=wealth,
                    gross=sum(map(abs, current.values())) / wealth,
                )
            )
    end = cash + sum(values(as_of_slot, 3).values())
    inventory = {f"{s}:{leg}": q for (s, leg), q in lots.items() if q}
    if as_of_slot == session_exit_slot and inventory:
        raise ValueError("Final account retains shares")
    return dict(
        ending_equity=end,
        net_pnl=end - equity,
        cost=sum(f["cost"] for f in ledger),
        fills=ledger,
        offers=offers,
        marks=marks,
        positions=inventory,
    )


def run_concentrated_day(
    bars_by_symbol,
    opening_ratios,
    spy_bars,
    catalysts=(),
    *,
    equity=50000,
    cost_bps=5,
    as_of_slot=77,
    session_exit_slot=77,
    source="sentiment",
    mode="selective",
    activity_medians=None,
    headline_evidence=None,
):
    options = dict(equity=equity, cost_bps=cost_bps, as_of_slot=as_of_slot,
                   session_exit_slot=session_exit_slot)
    if source == "sentiment":
        parent = run_catalyst_reentry_day(
            bars_by_symbol, opening_ratios, spy_bars, catalysts, **options
        )
    elif source == "price":
        parent = run_opening_press_day(bars_by_symbol, opening_ratios, **options)
    else:
        raise ValueError("Unsupported source strategy")
    if parent["state"] == "unavailable":
        return dict(state=parent["state"], reason=parent["reason"], net_pnl=None)
    ledger = allocate_fills(
        parent["events"], bars_by_symbol, spy_bars, mode=mode,
        activity_medians=activity_medians, headline_evidence=headline_evidence, **options
    )
    pending = []
    for intent in parent["pending"]:
        symbol, sleeve = intent["symbol"], intent["sleeve"]
        if sleeve == "all":
            shares = -sum(
                q
                for key, q in ledger["positions"].items()
                if key.split(":")[0] == symbol
            )
            pending.append(
                dict(
                    intent,
                    action="exit",
                    requested_signed_shares=shares,
                    boost_budget_shares=0,
                )
            )
            continue
        shares = intent["shares"]
        if intent.get("reason") == "press_trailing_exit":
            shares = -ledger["positions"].get(f"{symbol}:{sleeve}", 0)
            pending.append(
                dict(
                    intent,
                    action="exit",
                    requested_signed_shares=shares,
                    boost_budget_shares=0,
                )
            )
            continue
        boost = 0
        excess = None
        extra_evidence = {}
        if sleeve in BASE and shares:
            signal_slot = intent["signal_slot"]
            decision = _boost_decision(
                bars_by_symbol[symbol], spy_bars, symbol, signal_slot,
                1 if shares > 0 else -1, mode, activity_medians, headline_evidence,
            )
            excess = decision["signed_excess"]
            if mode == "participation":
                extra_evidence["participation"] = decision["participation"]
            if decision["selected"]:
                boost = floor(
                    EXTRA_BUDGET * equity / bars_by_symbol[symbol][signal_slot][3]
                )
        pending.append(
            dict(
                intent,
                action="entry",
                requested_signed_shares=shares + (boost if shares > 0 else -boost),
                boost_budget_shares=boost,
                signed_excess=excess,
                **extra_evidence,
            )
        )
    return dict(
        ledger,
        state=parent["state"],
        source=source,
        mode=mode,
        pending=pending,
        reference_pending=parent["pending"],
        reference_net=parent["net_pnl"],
    )
