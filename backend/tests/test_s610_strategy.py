from datetime import date

from app.broker.s610_strategy import plan, trading_sessions

S = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28", "2026-12-29", "2026-12-30"]
GO = "2026-12-21"


def sig(sym, rule="S10R", dist=-0.2):
    return {"symbol": sym, "rule": rule, "dist_hi60": dist}


def test_enters_today_in_priority_order_with_gross_cap():
    today = [sig("A", dist=-0.1), sig("B", dist=-0.4), sig("C", rule="S10"), sig("D", dist=-0.3)]
    held = {"X": -0.2, "Y": -0.2, "Z": -0.2}           # 60% already short, entered this week
    entries = {s: "2026-12-22" for s in "XYZ"}
    out, notes = plan(today, S, "2026-12-24", held, entries, can_enter=True, exiting_now=False, go_live=GO)
    assert out["B"] == -0.2 and out["D"] == -0.2       # farthest below the 60-day high first
    assert "A" not in out and notes["skipped"] == ["A"]  # only 40% room was left
    assert "C" not in out                                # other rules are not traded
    assert all(out[s] == "keep" for s in "XYZ")


def test_no_entry_after_deadline_at_exit_time_or_before_go_live():
    today = [sig("A")]
    assert plan(today, S, "2026-12-22", {}, {}, can_enter=False, exiting_now=False, go_live=GO)[0] == {}
    assert plan(today, S, "2026-12-22", {}, {}, can_enter=True, exiting_now=True, go_live=GO)[0] == {}
    assert plan(today, S, "2026-12-22", {}, {}, can_enter=True, exiting_now=False, go_live="2026-12-23")[0] == {}


def test_held_short_is_covered_at_the_end_of_its_fifth_session():
    held, entries = {"A": -0.2}, {"A": "2026-12-21"}
    assert plan(None, S, "2026-12-24", held, entries, True, exiting_now=True, go_live=GO)[0]["A"] == "keep"   # 4th session
    assert plan(None, S, "2026-12-28", held, entries, True, exiting_now=False, go_live=GO)[0]["A"] == "keep"  # 5th, before exit
    assert plan(None, S, "2026-12-28", held, entries, True, exiting_now=True, go_live=GO)[0]["A"] == 0.0      # 5th, exit window
    assert plan(None, S, "2026-12-29", held, entries, True, exiting_now=False, go_live=GO)[0]["A"] == 0.0     # missed exit -> cover


def test_longs_old_and_unknown_shorts_are_closed():
    out, notes = plan([sig("A")], S, "2026-12-22", {"OLD": 0.3, "OLDS": -0.1, "UNK": -0.1},
                      {"OLDS": "2026-12-18"}, True, False, go_live=GO)
    assert out["OLD"] == 0.0 and out["OLDS"] == 0.0 and out["UNK"] == 0.0
    assert sorted(notes["closed_unmatched"]) == ["OLD", "OLDS", "UNK"]
    assert out["A"] == -0.2


def test_missing_signals_open_nothing():
    out, _ = plan(None, S, "2026-12-22", {}, {}, True, False, go_live=GO)
    assert out == {}


def test_trading_sessions_skip_weekends_and_holidays():
    s = trading_sessions(date(2026, 12, 28), back=3)
    assert s[-1] == "2026-12-28" and "2026-12-25" not in s and "2026-12-26" not in s


def test_runner_entry_dates_come_from_latest_filled_sell():
    from types import SimpleNamespace
    import pandas as pd
    from app.broker.live_runner import LiveTradingRunner as R

    orders = [SimpleNamespace(symbol="A", side="OrderSide.SELL", filled_at=pd.Timestamp("2026-12-21 14:31", tz="UTC")),
              SimpleNamespace(symbol="A", side="OrderSide.BUY", filled_at=pd.Timestamp("2026-12-28 20:50", tz="UTC")),
              SimpleNamespace(symbol="A", side="OrderSide.SELL", filled_at=pd.Timestamp("2026-12-29 14:32", tz="UTC")),
              SimpleNamespace(symbol="B", side="OrderSide.SELL", filled_at=None)]
    seen = []
    client = SimpleNamespace(get_orders=lambda filter: seen.append(filter) or orders)
    fake = SimpleNamespace(adapter=SimpleNamespace(client=client), _order_field=R._order_field, _enum_text=R._enum_text)
    now = pd.Timestamp("2026-12-29 15:00", tz="UTC")
    out = R._s610_entry_dates(fake, now, {"A": -10, "B": -5, "L": 3})
    assert out == {"A": "2026-12-29"}
    assert seen[0].symbols == ["A", "B"]
    R._s610_entry_dates(fake, now, {"A": -10, "B": -5, "L": 3})
    assert len(seen) == 1                                # cached while the positions do not change


def test_live_engine_waits_for_0926_and_throttles_retries(tmp_path, monkeypatch):
    from datetime import datetime
    from app.broker import s610_live
    from app.research import s610_shadow as sh

    eng = s610_live.S610Live("k", "s", cache_dir=tmp_path)
    calls = []
    monkeypatch.setattr(eng, "_sessions", lambda today: calls.append(today) or (_ for _ in ()).throw(RuntimeError("down")))
    assert eng.signals(datetime(2026, 12, 21, 9, 20, tzinfo=sh.NY)) is None and calls == []   # before the news cut
    try:
        eng.signals(datetime(2026, 12, 21, 9, 27, tzinfo=sh.NY))
    except RuntimeError:
        pass
    assert eng.signals(datetime(2026, 12, 21, 9, 27, 5, tzinfo=sh.NY)) is None and len(calls) == 1   # no retry for 60 s


def test_borrow_block_reads_the_new_field_first_and_fails_closed():
    from types import SimpleNamespace as NS
    from app.broker.s610_strategy import borrow_block
    assert borrow_block(NS(shortable=True, borrow_status="easy_to_borrow")) is None          # old flag removed
    assert borrow_block(NS(shortable=True, borrow_status=NS(value="easy_to_borrow"))) is None  # SDK enum
    assert borrow_block(NS(shortable=True, borrow_status="hard_to_borrow", easy_to_borrow=True)) == "hard_to_borrow"
    assert borrow_block(NS(shortable=True, easy_to_borrow=True)) is None                     # old SDK
    assert borrow_block(NS(shortable=True)) == "hard_to_borrow"
    assert borrow_block(NS(shortable=False, borrow_status="easy_to_borrow")) == "not_shortable"
    assert borrow_block(NS(tradable=False, shortable=True, borrow_status="easy_to_borrow")) == "not_tradable"
    assert borrow_block({}) == "not_shortable"


def _targets(assets, plan_out, held=(), shorting=True):
    """Runs the real _s610_targets with a fake broker; returns (targets, status, asset lookups)."""
    from types import SimpleNamespace as NS
    import pandas as pd
    from app.broker.live_runner import LiveTradingRunner as R
    from app.broker.s610_strategy import CONFIGS
    calls = []

    def get_asset(s):
        calls.append(s)
        if isinstance(assets[s], Exception):
            raise assets[s]
        return assets[s]

    strategy = NS(name="s610_s10r_v1", gross_limit=1.0, symbol_limit=0.2, cost_bps=5.0, status={},
                  config=CONFIGS["s610_s10r_v1"], latest_prices=lambda syms: {s: 50.0 for s in syms})

    def weights(*a, **k):
        strategy.status = {"state": "holding", "entered": [s for s, w in plan_out.items() if w != "keep"]}
        return dict(plan_out)

    strategy.weights = weights
    r = R.__new__(R)
    r.adapter, r.strategy_params = NS(client=NS(get_asset=get_asset)), {"allow_shorting": True}
    r._s610_strategy, r._s610_entry_dates = strategy, lambda now, h: {}
    now = pd.Timestamp("2026-12-22 09:31", tz="America/New_York")
    for _ in range(3):                                      # three 2-second cycles
        r._s610_targets(now, now + pd.Timedelta(hours=6), {"shorting_enabled": shorting}, list(held), {}, 10000.0)
    return r._quant_targets, strategy.status, calls


def test_runner_blocks_only_the_names_that_cannot_be_borrowed():
    from types import SimpleNamespace as NS
    etb, htb = NS(shortable=True, borrow_status="easy_to_borrow"), NS(shortable=True, borrow_status="hard_to_borrow")
    held = [{"ticker": "H", "shares": -40, "current_price": 50.0}]
    t, st, calls = _targets({"A": etb, "B": htb, "C": RuntimeError("down")},
                            {"H": "keep", "A": -0.2, "B": -0.2, "C": -0.2}, held)
    assert t == {"H": -40, "A": -40}                        # held shorts are untouched, C does not stop the cycle
    assert st["entered"] == ["A"]
    assert st["borrow_blocked"] == {"B": "hard_to_borrow", "C": "asset_lookup_failed:RuntimeError"}
    assert sorted(calls) == ["A", "B", "C"]                 # one lookup each, not one per cycle


def test_runner_opens_nothing_when_the_account_cannot_short():
    from types import SimpleNamespace as NS
    t, st, calls = _targets({"A": NS(shortable=True, borrow_status="easy_to_borrow")}, {"A": -0.2}, shorting=False)
    assert t == {} and calls == [] and st["borrow_blocked"] == {"A": "account_shorting_disabled"}


def test_hedge_shares_follow_the_shorts_with_a_band():
    from app.broker.s610_strategy import hedge_shares
    assert hedge_shares(.7, 10000, 500, 0) == 14
    assert hedge_shares(.7, 10500, 500, 14) == 14 and hedge_shares(.7, 20000, 500, 14) == 28      # 5% off: left alone
    assert hedge_shares(.7, 0, 500, 14) == 0 and hedge_shares(0, 10000, 500, 14) == 0
    assert hedge_shares(.7, 10000, None, 14) == 14                                                # no price: unchanged


class Account:
    """A paper account that fills every market order at once; drives the real runner, strategy and order planner."""

    def __init__(self, runner_type, monkeypatch, name, signals, px, htb=()):
        from types import SimpleNamespace as NS
        import pandas as pd
        from app.broker.s610_strategy import CONFIGS, S610Strategy
        monkeypatch.setenv("QUANT_STRATEGY", name)
        self.px, self.shares, self.cash, self.sent, self.signals, self.pd = px, {}, 100000.0, [], signals, pd
        self.fills, self.lag = [], False
        s = S610Strategy.__new__(S610Strategy)
        s.name, s.config = name, CONFIGS[name]
        s.gross_limit, s.symbol_limit = 1 + s.config.hedge, max(.2, s.config.hedge)
        s.live = NS(signals=lambda now: self.signals.get(str(now.date()), []), status={})
        s.status, s.latest_prices = {}, lambda syms: {x: self.px[x] for x in syms}
        self.strategy = s
        r = self.runner = runner_type.__new__(runner_type)
        r.__dict__.update(strategy_params=runner_type._quant_policy_defaults(), _quant_submissions={}, _quant_status={}, _quant_targets={},
                          logs=[], action_logs=[], _s610_strategy=s)
        client = NS(get_asset=lambda x: NS(shortable=True, borrow_status="hard_to_borrow" if x in htb else "easy_to_borrow"),
                    get_orders=lambda filter: [] if self.lag else [NS(symbol=a, side="sell", filled_at=t) for a, side, t in self.fills if side == "sell"])
        r.adapter = NS(client=client, is_paper=True, get_clock=self.clock, submit_market_order=self.fill)
        r._quant_broker_snapshot = lambda: ([], [{"ticker": k, "shares": v, "current_price": self.px[k]} for k, v in self.shares.items() if v],
                                            {"equity": self.equity(), "buying_power": 4 * self.equity(), "shorting_enabled": True})
        r._save_liquidation_submissions = lambda: None
        r._record_execution_receipt = lambda payload: True

    def equity(self):
        return self.cash + sum(n * self.px[k] for k, n in self.shares.items())

    def clock(self):
        return dict(success=True, is_open=True, timestamp=self.now.isoformat(), next_close=str(self.now.date()) + "T16:00:00-05:00")

    def fill(self, symbol, qty, side, price=None, client_order_id=None):
        n = qty if side == "buy" else -qty
        self.shares[symbol] = self.shares.get(symbol, 0) + n
        self.cash -= n * self.px[symbol]
        self.fills.append((symbol, side, self.now.tz_convert("UTC")))
        self.sent.append((symbol, side, qty))
        return {"success": True, "status": "filled", "order_id": str(len(self.sent))}

    def run(self, when, cycles=4):
        self.now, self.sent = self.pd.Timestamp(when, tz="America/New_York"), []
        for _ in range(cycles):
            self.runner._run_quant_policy_cycle_unlocked()
        return self.sent

    def held(self):
        return {k: v for k, v in self.shares.items() if v}


def _account(monkeypatch, name, signals, px, **k):
    from app.broker.live_runner import LiveTradingRunner
    return Account(LiveTradingRunner, monkeypatch, name, signals, px, **k)


def test_v2_hedges_after_the_shorts_fill_and_unwinds_with_them(monkeypatch):
    a = _account(monkeypatch, "s610_s10r_v2", {"2026-12-21": [sig("A"), sig("B")], "2026-12-22": [sig("C")]}, {"A": 50., "B": 100., "C": 20., "SPY": 500.})
    sent = a.run("2026-12-21 09:31")
    assert sent == [("A", "sell", 200), ("B", "sell", 100), ("SPY", "buy", 28)]          # 10% each; 70% of $20,000
    assert a.run("2026-12-21 12:00") == []                                                # nothing to do: no churn
    a.run("2026-12-22 09:31")
    assert a.held()["C"] == -500 and a.held()["SPY"] == 42
    a.run("2026-12-28 15:52")                                                             # 5th session of A and B
    assert a.held() == {"C": -500, "SPY": 14}
    a.run("2026-12-29 15:52")
    assert a.held() == {}


def test_v1_never_buys_spy_and_closes_a_hedge_left_by_v2(monkeypatch):
    a = _account(monkeypatch, "s610_s10r_v1", {"2026-12-21": [sig("A")]}, {"A": 50., "SPY": 500.})
    assert a.run("2026-12-21 09:31") == [("A", "sell", 399)] and a.strategy.gross_limit == 1.0
    a.shares["SPY"] = 28
    assert a.run("2026-12-21 10:00") == [("SPY", "sell", 28)] and a.held() == {"A": -399}


def test_v2_gives_the_room_of_an_unborrowable_name_to_the_next_signal(monkeypatch):
    names = [sig(s, dist=-.9 + k / 20) for k, s in enumerate("ABCDEFGHIJKL")]
    px = {**dict.fromkeys("ABCDEFGHIJKL", 50.), "SPY": 500.}
    for name, want in (("s610_s10r_v1", set("BCDE")), ("s610_s10r_v2", set("BCDEFGHIJK"))):
        a = _account(monkeypatch, name, {"2026-12-21": names}, px, htb="A")
        a.run("2026-12-21 09:31")
        assert {s for s, n in a.held().items() if n < 0} == want, name
        assert a.strategy.status["borrow_blocked"] == {"A": "hard_to_borrow"}


def test_a_new_short_survives_a_late_order_list(monkeypatch):
    a = _account(monkeypatch, "s610_s10r_v1", {"2026-12-21": [sig("A")]}, {"A": 50., "SPY": 500.})
    a.lag = True                                            # the position is visible, its filled order is not yet
    assert a.run("2026-12-21 09:31") == [("A", "sell", 399)]
    a.lag = False
    a.run("2026-12-22 11:00")
    assert a.held() == {"A": -399}
