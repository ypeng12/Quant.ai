"""Render a paper account's daily and cumulative P&L from reconciled account-day rows."""

import argparse
from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path

import matplotlib as mpl
mpl.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager, ticker


INK = "#182C3E"
MUTED = "#526476"
GRID = "#D9E1E6"
GAIN = "#007869"
LOSS = "#B83D35"
LINE = "#264E70"


def money(value, digits=2):
    sign = "+" if value > 0 else "−" if value < 0 else ""
    return f"{sign}${abs(value):,.{digits}f}"


def validate(report):
    rows = report["rows"]
    prior = Decimal(str(report["baseline_equity"]))
    previous_day = date.fromisoformat(report["baseline_date"])
    cumulative = Decimal(0)
    for i, row in enumerate(rows):
        day = date.fromisoformat(row["date"])
        equity, pnl, flow = (Decimal(str(row[k])) for k in ("equity", "pnl", "flow"))
        cumulative += pnl
        if (day <= previous_day or equity - prior - flow != pnl
                or cumulative != Decimal(str(row["cumulative"]))
                or (row["partial"] and i < len(rows) - 1)):
            raise ValueError(f"Unreconciled account row on {day}")
        prior, previous_day = equity, day
    if (not rows or cumulative != Decimal(str(report["total_pnl"]))
            or prior != Decimal(str(report["current_equity"]))):
        raise ValueError("Account totals do not reconcile")
    return rows


def set_fonts():
    candidates = ["PingFang HK", "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei"]
    available = set(font_manager.get_font_names())
    fonts = [name for name in candidates if name in available]
    mpl.rcParams.update({"font.family": fonts + ["DejaVu Sans"], "text.parse_math": False,
                         "axes.unicode_minus": False, "figure.facecolor": "white",
                         "savefig.facecolor": "white", "axes.labelcolor": MUTED})


def plot(report, target):
    rows = validate(report)
    set_fonts()
    n = len(rows)
    xs = list(range(n))
    dates = [date.fromisoformat(row["date"]) for row in rows]
    cumulative = [row["cumulative"] for row in rows]
    daily = [row["pnl"] for row in rows]
    partial = rows[-1]["partial"]
    observed = datetime.fromisoformat(report["as_of_et"])
    stamp = observed.strftime("%H:%M") + " 美东"
    mark_label = "收盘后暂估" if rows[-1].get("mark_state") == "after_close" else "盘中"
    last_caption = mark_label + " " + stamp if partial else "收盘"
    fig = plt.figure(figsize=(12.8, 8.1))
    grid = fig.add_gridspec(2, 1, height_ratios=(1.05, 1), left=.09, right=.965,
                            bottom=.135, top=.745, hspace=.44)
    curve, bars = fig.add_subplot(grid[0]), fig.add_subplot(grid[1])
    total = report["total_pnl"]
    window = "最近三个交易周" if n == 15 else f"最近 {n} 个交易日"
    fig.text(.052, .938, "模拟账户  /  " + window, fontsize=23, color=INK, weight="bold")
    fig.text(.052, .881, money(total), fontsize=28, color=GAIN if total >= 0 else LOSS, weight="bold")
    pct = report["total_return_pct"]
    pct_label = f"{pct:+.2f}%    ·    " if pct is not None else ""
    fig.text(.265, .89, f"{pct_label}{n} 个交易日",
             fontsize=14, color=INK)
    fig.text(.052, .834,
             f"{dates[0]:%Y/%m/%d} 至 {dates[-1]:%m/%d}   |   期初权益 ${report['baseline_equity']:,.2f}"
             f"   →   期末权益 ${report['current_equity']:,.2f}（{last_caption}）",
             fontsize=12, color=MUTED)
    for ax in (curve, bars):
        ax.set_xlim(-.5, n - .5)
        for spine in ax.spines.values():
            spine.set_visible(False)
        ax.tick_params(length=0, colors=MUTED, labelsize=10, pad=5)
        ax.yaxis.set_major_locator(ticker.MaxNLocator(nbins=4, steps=[1, 2, 2.5, 5, 10]))
        ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda k, _: f"{k:,.0f}".replace("-", "−")))
        ax.grid(axis="y", color=GRID, linewidth=.65)
        ax.set_axisbelow(True)
        ax.axhline(0, color="#8FA0AC", lw=1)
        if partial:
            ax.axvspan(n-1.43, n-.52, color="#EAF0F5", zorder=-1)
    curve.set_title("累计净盈亏（美元）", loc="left", fontsize=14, color=INK, pad=10, weight="bold")
    solid = n - int(partial)
    curve.plot(xs[:solid], cumulative[:solid], color=LINE, lw=2.6, marker="o", ms=4)
    if partial and n > 1:
        curve.plot(xs[-2:], cumulative[-2:], color=LINE, lw=2, ls="--")
        curve.scatter(n-1, cumulative[-1], s=54, facecolors="white", edgecolors=LINE, lw=2, zorder=3)
    curve.set_xticks([])
    curve.margins(y=.18)
    if min(cumulative) < 0 and n >= 3:
        bottom = cumulative.index(min(cumulative))
        if bottom < solid:
            curve.annotate(f"{dates[bottom]:%m/%d}   {money(cumulative[bottom])}",
                           (bottom, cumulative[bottom]), xytext=(-9, -5), textcoords="offset points",
                           ha="right", va="top", fontsize=10, color=LINE)
    bars.set_title("每日净盈亏（美元）", loc="left", fontsize=14, color=INK, pad=10, weight="bold")
    spread = max(1, max(daily) - min(daily))
    bars.set_ylim(min(min(daily), 0) - .24 * spread, max(max(daily), 0) + .25 * spread)
    for x, value in enumerate(daily):
        color = GAIN if value > 0 else LOSS if value < 0 else MUTED
        live = partial and x == n-1
        if value:
            bars.bar(x, value, width=.53, color="white" if live else color, edgecolor=color,
                     hatch="////" if live else None, lw=1.3 if live else 0)
        else:
            bars.plot([x-.19, x+.19], [0, 0], color="#8394A1", lw=2.2)
        bars.annotate(f"{value:+,.2f}".replace("-", "−") if value else "0", (x, value),
                      xytext=(0, 5 if value >= 0 else -5), textcoords="offset points",
                      va="bottom" if value >= 0 else "top", ha="center", color=color, fontsize=8.5)
    bars.set_xticks(xs, [day.strftime("%m/%d") for day in dates])
    fig.text(.052, .058, "来源  Alpaca Paper 账户权益与资金流水。已扣已入账费用，包含持仓浮盈亏。",
             fontsize=10.5, color=MUTED)
    if partial:
        fig.text(.965, .058, f"虚线及斜纹为 {dates[-1]:%m/%d} {mark_label}数值。", ha="right",
                 fontsize=10.5, color=MUTED)
    target.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(target, dpi=175)
    plt.close(fig)


def compare_cooldown(report, trial, target):
    rows = validate(report)
    if (report["as_of_et"] != trial["as_of_et"] or
            [r["date"] for r in rows] != [r["date"] for r in trial["rows"]] or
            any(r["skipped"] for r in trial["open_episodes"])):
        raise ValueError("The account and replay need matching dates, marks and ending inventory")
    set_fonts()
    saved, missed, delta = [sum(r[k] for r in trial["rows"]) for k in
                            ("avoided_gross_losses", "missed_gross_wins", "delta_zero_fee_credit")]
    if abs(saved-missed-delta) > .01:
        raise ValueError("Replay attribution does not reconcile")
    actual = report["total_pnl"]
    bridge, candidate = actual + saved, actual + delta
    fig, ax = plt.subplots(figsize=(10.5, 5.7))
    fig.subplots_adjust(left=.115, right=.95, bottom=.25, top=.77)
    fig.text(.055, .91, "如果连续做错两次，暂停该股 30 分钟", fontsize=21, color=INK, weight="bold")
    mark = datetime.fromisoformat(report["as_of_et"]).strftime("%m/%d %H:%M")
    fig.text(.055, .837, f"同一批模拟成交   |   {rows[0]['date']} 至 {mark} 美东   |   金额为美元",
             fontsize=12, color=MUTED)
    ax.axhline(0, color="#8FA0AC", lw=1)
    for i, (start, end) in enumerate([(0, actual), (actual, bridge), (bridge, candidate), (0, candidate)]):
        color = [LINE, GAIN, LOSS, LINE][i]
        ax.bar(i, abs(end-start), width=.60, bottom=min(start, end),
               color="white" if i == 3 else color, edgecolor=color, hatch="///" if i == 3 else None)
        display = (actual, saved, -missed, candidate)[i]
        ax.annotate(money(display), (i, min(start, end) if i in (0, 3) else max(start, end)),
                    xytext=(0, -5 if i in (0, 3) else 5), textcoords="offset points",
                    ha="center", va="top" if i in (0, 3) else "bottom", fontsize=13, color=color)
        if i < 3:
            ax.plot([i+.30, i+.70], [end, end], lw=1, ls="--", color=MUTED)
    ax.set_xticks(range(4), ["账户实际净盈亏", "避开的亏损", "错过的盈利", "新规则估算净盈亏"])
    ax.set_xlim(-.48, 3.48)
    ax.tick_params(length=0, labelcolor=MUTED, pad=7)
    ax.yaxis.set_major_locator(ticker.MaxNLocator(nbins=5))
    ax.yaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}"))
    ax.grid(axis="y", color=GRID, lw=.6)
    ax.set_axisbelow(True)
    low, high = min(0, actual, bridge, candidate), max(0, actual, bridge, candidate)
    pad = max(1, (high - low)*.21)
    ax.set_ylim(low-pad, high+pad)
    for spine in ax.spines.values():
        spine.set_visible(False)
    fig.text(.055, .113, f"回放与原账户相差 {money(delta)}。按原模拟成交价和股数回放，保留原已入账费用和期末持仓。",
             fontsize=11, color=INK)
    fig.text(.055, .057, "历史回放。被跳过的交易不再分配资金，成交价格及其他订单保持原记录。", fontsize=10, color=MUTED)
    target.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(target, dpi=175)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--episode-replay", type=Path, help="Generate a matched cooldown attribution chart")
    args = parser.parse_args()
    report = json.loads(args.report.read_text())
    if args.episode_replay:
        compare_cooldown(report, json.loads(args.episode_replay.read_text()), args.output)
    else:
        plot(report, args.output)
