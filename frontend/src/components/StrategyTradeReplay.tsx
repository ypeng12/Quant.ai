import { useEffect, useMemo, useRef, useState } from 'react';
import { createChart, type SeriesMarker, type Time } from 'lightweight-charts';
import { API_BASE } from '../config';

interface Trade {
  symbol: string;
  entry_date: string;
  exit_date: string;
  entry_px: number;
  exit_px: number;
  notional: number;
  ret: number;
  pnl: number;
  bars: [string, number, number, number, number][];
  why: { run3: number; rank: number; below_high: number };
}

const percent = (value: number, digits = 2) => `${value > 0 ? '+' : ''}${value.toFixed(digits)}%`;
const dollars = (value: number) => `${value < 0 ? '-' : '+'}$${Math.abs(value).toLocaleString('en-US')}`;
const shortDate = (value: string) => new Date(`${value}T12:00:00Z`).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });

function CandleChart({ trade }: { trade: Trade }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!box.current) return;
    const chart = createChart(box.current, {
      autoSize: true,
      layout: { background: { color: 'transparent' }, textColor: '#9db0c1' },
      grid: { vertLines: { visible: false }, horzLines: { color: '#1d2a3a' } },
      rightPriceScale: { borderColor: '#2a3a4d' },
      timeScale: { borderColor: '#2a3a4d' },
    });
    const candles = chart.addCandlestickSeries({
      upColor: '#26a65b', downColor: '#d9534f', wickUpColor: '#26a65b', wickDownColor: '#d9534f', borderVisible: false, priceLineVisible: false, lastValueVisible: false,
    });
    candles.setData(trade.bars.map(([time, open, high, low, close]) => ({ time, open, high, low, close })));
    const markers: SeriesMarker<Time>[] = [
      { time: trade.entry_date, position: 'aboveBar', shape: 'arrowDown', color: '#f5a524', text: 'Short at open' },
      { time: trade.exit_date, position: 'belowBar', shape: 'arrowUp', color: '#5aa9f5', text: 'Cover at close' },
    ];
    candles.setMarkers(markers);
    candles.createPriceLine({ price: trade.entry_px, color: '#f5a524', lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: 'Entry' });
    candles.createPriceLine({ price: trade.exit_px, color: '#5aa9f5', lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: 'Exit' });
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [trade]);
  return <div ref={box} className="str-chart" role="img"
    aria-label={`${trade.symbol} daily candles. Short at ${trade.entry_px} on ${trade.entry_date}, covered at ${trade.exit_px} on ${trade.exit_date}, return ${percent(trade.ret)}.`} />;
}

export function StrategyTradeReplay() {
  const [trades, setTrades] = useState<Trade[]>([]);
  const [failed, setFailed] = useState(false);
  const [index, setIndex] = useState(0);
  const [filter, setFilter] = useState<'all' | 'wins' | 'losses'>('all');

  useEffect(() => {
    const controller = new AbortController();
    fetch(`${API_BASE}/charts/strategy_trades.json`, { signal: controller.signal })
      .then(response => { if (!response.ok) throw new Error(String(response.status)); return response.json() as Promise<{ trades: Trade[] }>; })
      .then(result => setTrades(result.trades))
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, []);

  const shown = useMemo(() => trades.filter(trade => filter === 'all' || (filter === 'wins' ? trade.ret > 0 : trade.ret <= 0)), [trades, filter]);
  if (failed) return <p role="alert" className="str-message">The trades could not be loaded. Reload the page to try again.</p>;
  if (!shown.length) return <p role="status" className="str-message">Loading trades…</p>;
  const at = Math.min(index, shown.length - 1);
  const trade = shown[at];
  const wins = trades.filter(item => item.ret > 0).length;
  const filters = [['all', `All ${trades.length}`], ['wins', `Wins ${wins}`], ['losses', `Losses ${trades.length - wins}`]] as const;

  return <div className="str">
    <section className="str-main" aria-label="Selected trade">
      <div className="str-head">
        <div>
          <h2>{trade.symbol}</h2>
          <p>Short from {shortDate(trade.entry_date)} to {shortDate(trade.exit_date)}, 2026</p>
        </div>
        <div className="str-nav">
          <button onClick={() => setIndex(at - 1)} disabled={at === 0}>Newer</button>
          <span>{at + 1} of {shown.length}</span>
          <button onClick={() => setIndex(at + 1)} disabled={at >= shown.length - 1}>Older</button>
        </div>
      </div>
      <dl className="str-stats">
        <div><dt>Return</dt><dd className={trade.ret >= 0 ? 'up' : 'down'}>{percent(trade.ret)}</dd></div>
        <div><dt>Profit or loss</dt><dd className={trade.pnl >= 0 ? 'up' : 'down'}>{dollars(trade.pnl)}</dd></div>
        <div><dt>Entry price</dt><dd>${trade.entry_px.toFixed(2)}</dd></div>
        <div><dt>Exit price</dt><dd>${trade.exit_px.toFixed(2)}</dd></div>
        <div><dt>Position size</dt><dd>${trade.notional.toLocaleString('en-US')}</dd></div>
      </dl>
      <CandleChart trade={trade} />
      <div className="str-why">
        <h3>Why the strategy made this trade</h3>
        <ol>
          <li><span>The price jumped</span><b>{percent(trade.why.run3, 1)} vs SPY in 3 days</b><small>Rule: at least +10%</small></li>
          <li><span>The news kept praising it</span><b>Sentiment above {trade.why.rank}% of stocks</b><small>Rule: top half, with news that morning</small></li>
          <li><span>It was still a bounce</span><b>{trade.why.below_high}% below its 60-day high</b><small>Rule: at least 7% below</small></li>
          <li><span>No earnings surprise</span><b>No release in 5 sessions</b><small>Rule: skip recent earnings</small></li>
        </ol>
        <p>{trade.ret > 0
          ? `Result: the excitement faded. The price moved from $${trade.entry_px.toFixed(2)} to $${trade.exit_px.toFixed(2)}, and the short earned ${percent(trade.ret)}.`
          : `Result: the move did not reverse in time. The price went from $${trade.entry_px.toFixed(2)} to $${trade.exit_px.toFixed(2)}, and the short lost ${Math.abs(trade.ret).toFixed(2)}%.`}</p>
      </div>
      <p className="str-note">Daily candles. Historical simulation from $100,000 on June 1, 2026; not account trades. Returns include a 0.10% round-trip cost.</p>
    </section>
    <section className="str-side" aria-label="All trades">
      <div className="str-filter">{filters.map(([id, label]) =>
        <button key={id} aria-pressed={filter === id} onClick={() => { setFilter(id); setIndex(0); }}>{label}</button>)}</div>
      <div className="str-list">{shown.map((item, i) => <button key={`${item.symbol}-${item.entry_date}`} aria-current={i === at} onClick={() => setIndex(i)}>
        <strong>{item.symbol}</strong><span>{shortDate(item.entry_date)}</span><b className={item.ret >= 0 ? 'up' : 'down'}>{percent(item.ret, 1)}</b>
      </button>)}</div>
    </section>
  </div>;
}
