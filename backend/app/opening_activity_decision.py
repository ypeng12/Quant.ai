"""Stateless decision evaluation for one regular US trading session."""

from datetime import date, datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .research.session_clock import FIVE_MINUTES, session_bounds, validate_session_cutoff
from .research.opening_press import (
    COMMON,
    DEFAULT_EXIT_MODE,
    SLEEVES,
    run_opening_press_day,
)


class DecisionRoute(APIRoute):
    """Report invalid fields without echoing submitted price data or invalid numbers."""

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def validate(request: Request):
            try:
                return await handle(request)
            except RequestValidationError as exc:
                errors = [
                    dict(loc=err["loc"], msg=err["msg"], type=err["type"])
                    for err in exc.errors()
                ]
                raise HTTPException(status_code=422, detail=errors) from exc

        return validate


router = APIRouter(
    prefix="/api/research/opening_activity",
    tags=["Research"],
    route_class=DecisionRoute,
)
Symbol = Literal["NVDA", "SNDK", "TSLA"]
Price = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Nonnegative = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class ClosedBar(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    slot: int = Field(
        ge=0, le=77, description="0 is the 09:30 New York five-minute bar."
    )
    open: Price
    high: Price
    low: Price
    close: Price
    volume: Nonnegative

    @model_validator(mode="after")
    def validate_range(self):
        if (
            not self.low
            <= min(self.open, self.close)
            <= max(self.open, self.close)
            <= self.high
        ):
            raise ValueError("High and low must include both the open and close.")
        return self


class SessionPricesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    as_of_slot: int = Field(
        ge=-1,
        le=77,
        description="Last fully completed five-minute bar. Use -1 before the first close.",
    )
    bars_by_symbol: dict[Symbol, Annotated[list[ClosedBar], Field(max_length=78)]]
    opening_ratios: dict[Symbol, Nonnegative] | None = Field(
        default=None,
        description="At 09:45, each stock's first-15-minute dollar volume divided by its median over 14 preceding full sessions.",
    )
    equity: Price = Field(
        description="Opening equity in USD, with simulated positions initially flat."
    )
    cost_bps: Literal[2, 5] = Field(
        default=2, description="Assumed execution friction per side in basis points."
    )

    @model_validator(mode="after")
    def validate_cutoff(self):
        if set(self.bars_by_symbol) != set(COMMON):
            raise ValueError("Supply all three symbols: NVDA, SNDK and TSLA.")
        expected = list(range(self.as_of_slot + 1))
        for bars in self.bars_by_symbol.values():
            if [bar.slot for bar in bars] != expected:
                raise ValueError(
                    "Each series must contain one bar per slot, in order, from 0 through as_of_slot. Later bars are not accepted."
                )
        if self.as_of_slot < 2 and self.opening_ratios is not None:
            raise ValueError(
                "The opening ratios are unavailable until the 09:45 close."
            )
        if self.as_of_slot >= 2 and set(self.opening_ratios or {}) != set(COMMON):
            raise ValueError("All three opening ratios are required from 09:45 onward.")
        return self


class OpeningActivityRequest(SessionPricesRequest):
    session: str | None = Field(
        default=None, pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="XNYS trading date. If omitted, use the original regular-session schedule.",
    )
    mode: Literal["first_eligible", "fixed", "confirmed"] = "first_eligible"
    exit_mode: Literal["midpoint", "trail_add", "confirm_midpoint", "both"] | None = (
        None
    )


class CatalystAssessment(BaseModel):
    """Trading fields from a 610 classifier record; archive metadata may accompany them."""

    model_config = ConfigDict(extra="ignore", strict=True)
    eligible: bool
    event_type: str = Field(min_length=1, max_length=100)
    direction: Literal[-1, 0, 1]


class CatalystVersion(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    id: str = Field(min_length=1, max_length=100)
    version_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    headline_hash: str = Field(
        pattern=r"^[0-9a-f]{64}$",
        description="SHA-256 of the full lowercased (casefold), whitespace-normalized UTF-8 headline.",
    )
    created_at: str
    updated_at: str
    actual_received_at: str
    classified_at: str | None = None
    assessments: dict[Symbol, CatalystAssessment] = Field(default_factory=dict)


class CatalystDecisionRequest(SessionPricesRequest):
    compare_concentration: bool = Field(
        default=False,
        description="Also simulate the selective relative-strength sizing of the same entries.",
    )
    session: str = Field(
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="XNYS trading date in America/New_York, including scheduled early closes.",
    )
    benchmark_bars: Annotated[list[ClosedBar], Field(max_length=78)]
    versions: list[CatalystVersion] = Field(
        max_length=10000,
        description=(
            "All revisions of each relevant article, including excluded and pending revisions. "
            "Supply actual receipt and classification completion timestamps. Empty for no observed news."
        ),
    )

    @model_validator(mode="after")
    def validate_catalyst_inputs(self):
        if [b.slot for b in self.benchmark_bars] != list(range(self.as_of_slot + 1)):
            raise ValueError(
                "Supply exactly the completed SPY bars through as_of_slot."
            )
        if len({v.version_sha256 for v in self.versions}) != len(self.versions):
            raise ValueError("Each article version must appear once.")
        if any(v.assessments and not v.classified_at for v in self.versions):
            raise ValueError("A classified assessment requires its completion time.")
        return self


def dated_exit_slot(session, as_of_slot):
    opening, _, slot = session_bounds(session)
    validate_session_cutoff(as_of_slot, slot)
    if opening + FIVE_MINUTES * (as_of_slot + 1) > datetime.now(timezone.utc):
        raise ValueError("The requested session boundary has not occurred")
    return slot


def share_targets(result):
    """Reconcile filled shares by sleeve, then apply only known pending intents."""
    filled = {sleeve: dict.fromkeys(result["selected"], 0) for sleeve in SLEEVES}
    for event in result["events"]:
        filled[event["sleeve"]][event["symbol"]] += event["signed_shares"]
    intended = {sleeve: dict(stocks) for sleeve, stocks in filled.items()}
    for intent in result["pending"]:
        sleeve, symbol = intent["sleeve"], intent["symbol"]
        if sleeve == "all":
            for positions in intended.values():
                positions[symbol] = 0
        else:
            intended[sleeve][symbol] += intent["shares"]
    return {"filled_shares": filled, "next_open_intended_shares": intended}


@router.post(
    "/decision", summary="Evaluate a frozen opening-activity strategy on completed bars"
)
def opening_activity_decision(payload: OpeningActivityRequest):
    exit_mode = payload.exit_mode or (
        DEFAULT_EXIT_MODE if payload.mode == "first_eligible" else "midpoint"
    )
    bars = {
        symbol: {b.slot: (b.open, b.high, b.low, b.close, b.volume) for b in series}
        for symbol, series in payload.bars_by_symbol.items()
    }
    try:
        session_exit_slot = (
            dated_exit_slot(date.fromisoformat(payload.session), payload.as_of_slot)
            if payload.session is not None else 77
        )
        result = run_opening_press_day(
            bars,
            payload.opening_ratios or {},
            equity=payload.equity,
            cost_bps=payload.cost_bps,
            as_of_slot=payload.as_of_slot,
            session_exit_slot=session_exit_slot,
            enable_press=payload.mode != "fixed",
            press_mode="confirmed" if payload.mode == "confirmed" else "first_eligible",
            exit_mode=exit_mode,
        )
    except (ArithmeticError, AssertionError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail="The model could not value this price path with the supplied equity and costs.",
        ) from exc
    return dict(
        strategy_id=(
            f"opening_activity.{payload.mode}.v1"
            if exit_mode == "midpoint"
            else f"opening_activity.{payload.mode}.{exit_mode}.v1"
        ),
        mode=payload.mode,
        exit_mode=exit_mode,
        evaluation_kind="hypothetical_intraday_replay",
        as_of_slot=payload.as_of_slot,
        opening_equity=payload.equity,
        cost_bps_per_side=payload.cost_bps,
        state=result["state"],
        reason=result.get("reason"),
        selected=result["selected"],
        positions=result["positions"],
        targets=share_targets(result),
        pending=result["pending"],
        simulated_fills=result["events"],
        ending_equity=result["ending_equity"],
        pnl={
            k: result[k]
            for k in ("gross_pnl", "cost", "net_pnl", "realized_net", "unrealized_pnl")
        },
        sleeves=result["sleeves"],
    )


@router.post(
    "/catalyst-decision",
    summary="Evaluate issuer disclosures and price reaction on completed bars",
)
def catalyst_decision(payload: CatalystDecisionRequest):
    from .research.catalyst_clock import evaluate_observed_session

    try:
        session = date.fromisoformat(payload.session)
        session_exit_slot = dated_exit_slot(session, payload.as_of_slot)

        def series(bars):
            return {b.slot: (b.open, b.high, b.low, b.close, b.volume) for b in bars}

        result = evaluate_observed_session(
            {s: series(bars) for s, bars in payload.bars_by_symbol.items()},
            payload.opening_ratios or {},
            series(payload.benchmark_bars),
            [v.model_dump() for v in payload.versions],
            session,
            equity=payload.equity,
            cost_bps=payload.cost_bps,
            as_of_slot=payload.as_of_slot,
            compare_concentration=payload.compare_concentration,
            session_exit_slot=session_exit_slot,
        )
    except (ValueError, ArithmeticError) as exc:
        raise HTTPException(
            status_code=422,
            detail="Invalid session, news version chronology or price path.",
        ) from exc
    return {
        **result,
        "evaluation_kind": "hypothetical_intraday_replay",
        "news_clock": "Caller-supplied classification and first receipt times",
        "session": payload.session,
        "as_of_slot": payload.as_of_slot,
        "cost_bps_per_side": payload.cost_bps,
        "opening_equity": payload.equity,
    }
