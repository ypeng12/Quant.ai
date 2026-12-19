import { useEffect, useMemo, useRef, useState } from 'react';
import { createChart, type IChartApi, type ISeriesApi, type SeriesMarker, type Time } from 'lightweight-charts';
import { API_BASE } from '../config';

/** date, open, high, low, close, volume, 3-day gain vs SPY, sentiment rank, % below the 60-day high, flags (1 news, 2 earnings) */
type Bar = [string, number, number, number, number, number, number | null, number | null, number | null, number];

interface Trade {
  symbol: string;
  entry_date: string;
  exit_date: string;
  entry_px: number;
  exit_px: number;
  notional: number;
  ret: number;
  pnl: number;
  bars: Bar[];
}

const percent = (value: number, digits = 2) => `${value > 0 ? '+' : ''}${value.toFixed(digits)}%`;
const dollars = (value: number) => `${value < 0 ? '-' : '+'}$${Math.abs(Math.round(value)).toLocaleString('en-US')}`;
const shortDate = (value: string) => new Date(`${value}T12:00:00Z`).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });
const openReturn = (trade: Trade, bar: Bar) => -(bar[4] / trade.entry_px - 1) * 100;
const held = (trade: Trade, bar: Bar) => bar[0] >= trade.entry_date && bar[0] <= trade.exit_date;

interface Series {
  candles: ISeriesApi<'Candlestick'>;
  volume: ISeriesApi<'Histogram'>;
  rank: ISeriesApi<'Line'>;
  half: ISeriesApi<'Line'>;
  pnl: ISeriesApi<'Histogram'>;
}

function ReplayChart({ trade, count, onInspect }: { trade: Trade; count: number; onInspect: (index: number | null) => void }) {
  const box = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const series = useRef<Series | null>(null);
  const inspect = useRef(onInspect);
  useEffect(() => { inspect.current = onInspect; }, [onInspect]);

  useEffect(() => {
    if (!box.current) return;
    const created = createChart(box.current, {
      autoSize: true,
      layout: { background: { color: 'transparent' }, textColor: '#9db0c1' },
      grid: { vertLines: { visible: false }, horzLines: { color: '#182433' } },
      rightPriceScale: { borderColor: '#2a3a4d', scaleMargins: { top: 0.05, bottom: 0.47 } },
      timeScale: { borderColor: '#2a3a4d' },
    });
    const quiet = { priceLineVisible: false, lastValueVisible: false } as const;
    const pane = (id: string, top: number, bottom: number) => created.priceScale(id).applyOptions({ scaleMargins: { top, bottom } });
    const candles = created.addCandlestickSeries({ ...quiet, upColor: '#26a65b', downColor: '#d9534f', wickUpColor: '#26a65b', wickDownColor: '#d9534f', borderVisible: false });
    // The lower panes share the price axis, so hide labels below the candles.
    const floor = Math.min(...trade.bars.map(bar => bar[3])) * 0.97;
    candles.applyOptions({ priceFormat: { type: 'custom', minMove: 0.01, formatter: (price: number) => price < floor ? '' : price.toFixed(2) } });
    const volume = created.addHistogramSeries({ ...quiet, priceScaleId: 'volume', color: '#41566d' });
    pane('volume', 0.57, 0.33);
    const rank = created.addLineSeries({ ...quiet, priceScaleId: 'rank', color: '#338ced', lineWidth: 2, autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }) });
    const half = created.addLineSeries({ ...quiet, priceScaleId: 'rank', color: '#5c7188', lineWidth: 1, lineStyle: 2, crosshairMarkerVisible: false });
    pane('rank', 0.72, 0.17);
    const pnl = created.addHistogramSeries({ ...quiet, priceScaleId: 'pnl', base: 0 });
    pane('pnl', 0.88, 0.01);
    candles.createPriceLine({ price: trade.entry_px, color: '#f5a524', lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: 'Entry' });
    created.subscribeCrosshairMove(event => {
      const index = event.time ? trade.bars.findIndex(bar => bar[0] === event.time) : -1;
      inspect.current(index >= 0 ? index : null);
    });
    chart.current = created;
    series.current = { candles, volume, rank, half, pnl };
    return () => { created.remove(); chart.current = null; series.current = null; };
  }, [trade]);

  useEffect(() => {
    const target = series.current;
    if (!target) return;
    const bars = trade.bars;
    const seen = bars.slice(0, count);
    target.candles.setData(bars.map((bar, i) => i < count ? { time: bar[0], open: bar[1], high: bar[2], low: bar[3], close: bar[4] } : { time: bar[0] }));
    target.volume.setData(seen.map(bar => ({ time: bar[0], value: bar[5] })));
    target.rank.setData(seen.map(bar => bar[7] === null ? { time: bar[0] } : { time: bar[0], value: bar[7] }));
    target.half.setData(bars.map(bar => ({ time: bar[0], value: 50 })));
    target.pnl.setData(seen.map(bar => {
      if (!held(trade, bar)) return { time: bar[0] };
      const value = openReturn(trade, bar);
      return { time: bar[0], value, color: value >= 0 ? '#3ccf5a' : '#ff6b6b' };
    }));
    const markers: SeriesMarker<Time>[] = [];
    if (seen.some(bar => bar[0] === trade.entry_date)) markers.push({ time: trade.entry_date, position: 'aboveBar', shape: 'arrowDown', color: '#f5a524', text: 'Short at open' });
    if (seen.some(bar => bar[0] === trade.exit_date)) markers.push({ time: trade.exit_date, position: 'belowBar', shape: 'arrowUp', color: '#5aa9f5', text: 'Cover at close' });
    target.candles.setMarkers(markers);
    chart.current?.timeScale().fitContent();
  }, [trade, count]);

  return <div className="str-chart-wrap">
    <div ref={box} className="str-chart" role="img"
      aria-label={`${trade.symbol} daily candles, volume, sentiment rank and open profit. Short at ${trade.entry_px} on ${trade.entry_date}, covered at ${trade.exit_px} on ${trade.exit_date}, return ${percent(trade.ret)}.`} />
    <span style={{ top: '0.5%' }}>Price</span><span style={{ top: '53%' }}>Volume</span>
    <span style={{ top: '66.5%' }}>Sentiment rank (dashed line: 50)</span><span style={{ top: '83%' }}>Open profit</span>
  </div>;
}

function status(trade: Trade, index: number): { label: string; text: string; tone: string } {
  const bar = trade.bars[index];
  const entry = trade.bars.findIndex(item => item[0] === trade.entry_date);
  const exit = trade.bars.findIndex(item => item[0] === trade.exit_date);
  if (index === entry) return { label: 'Sell short', tone: 'act', text: `All rules pass before the open. Short at $${trade.entry_px.toFixed(2)}.` };
  if (index === exit) return { label: 'Cover', tone: 'act', text: `Fifth session. Close the trade at $${trade.exit_px.toFixed(2)} for ${percent(trade.ret)} after costs.` };
  if (index > entry && index < exit) return { label: `Holding, day ${index - entry + 1} of ${exit - entry + 1}`, tone: 'hold', text: `Open profit at the close: ${percent(openReturn(trade, bar))}.` };
  if (index > exit) return { label: 'Closed', tone: 'wait', text: 'The trade is finished. Later days are shown for comparison.' };
  return checks(bar).every(check => check.pass)
    ? { label: 'Signal', tone: 'hold', text: 'All rules pass, but this trade starts later. Capital was in use or another trade in this stock was open.' }
    : { label: 'Waiting', tone: 'wait', text: 'At least one rule fails, so the system does nothing.' };
}

function checks(bar: Bar) {
  const [, , , , , , run, rank, below, flags] = bar;
  return [
    { name: 'Price jump', value: run === null ? 'No data' : `${percent(run, 1)} vs SPY in 3 days`, rule: 'At least +10%', pass: run !== null && run >= 9.95 },
    { name: 'Accumulated sentiment', value: rank === null ? 'Not ranked' : `Above ${rank}% of stocks`, rule: 'Top half', pass: rank !== null && rank >= 50 },
    { name: 'News this morning', value: flags & 1 ? 'Yes' : 'No', rule: 'Needed', pass: Boolean(flags & 1) },
    { name: 'Room below the high', value: below === null ? 'No data' : `${below}% below 60-day high`, rule: 'At least 7%', pass: below !== null && below >= 6.95 },
    { name: 'Earnings', value: flags & 2 ? 'Recent release' : 'None in 5 sessions', rule: 'No recent release', pass: !(flags & 2) },
  ];
}

export function StrategyTradeReplay() {
  const [trades, setTrades] = useState<Trade[]>([]);
  const [failed, setFailed] = useState(false);
  const [index, setIndex] = useState(0);
  const [filter, setFilter] = useState<'all' | 'wins' | 'losses'>('all');
  const [count, setCount] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [hover, setHover] = useState<number | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    fetch(`${API_BASE}/charts/strategy_trades.json`, { signal: controller.signal })
      .then(response => { if (!response.ok) throw new Error(String(response.status)); return response.json() as Promise<{ trades: Trade[] }>; })
      .then(result => setTrades(result.trades))
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, []);

  const shown = useMemo(() => trades.filter(trade => filter === 'all' || (filter === 'wins' ? trade.ret > 0 : trade.ret <= 0)), [trades, filter]);
  const at = Math.min(index, Math.max(0, shown.length - 1));
  const trade = shown[at];
  const total = trade?.bars.length ?? 0;
  const visible = count === null ? total : Math.min(count, total);
  const running = playing && visible < total;

  useEffect(() => {
    if (!running) return;
    const timer = window.setTimeout(() => setCount(visible + 1), 900 / speed);
    return () => window.clearTimeout(timer);
  }, [running, visible, speed]);

  if (failed) return <p role="alert" className="str-message">The trades could not be loaded. Reload the page to try again.</p>;
  if (!trade) return <p role="status" className="str-message">Loading trades…</p>;

  const choose = (next: number) => { setIndex(next); setCount(null); setPlaying(false); setHover(null); };
  const step = (next: number) => { setPlaying(false); setHover(null); setCount(Math.max(1, Math.min(total, next))); };
  const entryAt = trade.bars.findIndex(bar => bar[0] === trade.entry_date);
  const play = () => {
    if (running) { setPlaying(false); return; }
    if (visible >= total) setCount(Math.max(1, entryAt - 8));
    setHover(null);
    setPlaying(true);
  };
  // With the full chart open, start on the entry day, because that is the decision to explain.
  const day = hover !== null && hover < visible ? hover : count === null ? entryAt : visible - 1;
  const bar = trade.bars[day];
  const now = status(trade, day);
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
          <button onClick={() => choose(at - 1)} disabled={at === 0}>Newer trade</button>
          <span>{at + 1} of {shown.length}</span>
          <button onClick={() => choose(at + 1)} disabled={at >= shown.length - 1}>Older trade</button>
        </div>
      </div>
      <dl className="str-stats">
        <div><dt>Return</dt><dd className={trade.ret >= 0 ? 'up' : 'down'}>{percent(trade.ret)}</dd></div>
        <div><dt>Profit or loss</dt><dd className={trade.pnl >= 0 ? 'up' : 'down'}>{dollars(trade.pnl)}</dd></div>
        <div><dt>Entry price</dt><dd>${trade.entry_px.toFixed(2)}</dd></div>
        <div><dt>Exit price</dt><dd>${trade.exit_px.toFixed(2)}</dd></div>
        <div><dt>Position size</dt><dd>${trade.notional.toLocaleString('en-US')}</dd></div>
      </dl>
      <div className="str-play">
        <button className="primary" onClick={play}>{running ? 'Pause' : 'Play day by day'}</button>
        <button onClick={() => step(visible - 1)} disabled={visible <= 1}>Previous day</button>
        <button onClick={() => step(visible + 1)} disabled={visible >= total}>Next day</button>
        {[1, 2, 5].map(value => <button key={value} aria-pressed={speed === value} aria-label={`${value} times speed`} onClick={() => setSpeed(value)}>{value}x</button>)}
        <input type="range" min={1} max={total} value={visible} aria-label="Replay day" onChange={event => step(Number(event.target.value))} />
        <button onClick={() => { setPlaying(false); setCount(null); }} disabled={count === null}>Show all</button>
      </div>
      <ReplayChart key={`${trade.symbol}-${trade.entry_date}`} trade={trade} count={visible} onInspect={setHover} />
      <p className="str-note">Point to a candle to inspect that day. Historical simulation from $100,000 on June 1, 2026; not account trades. The return includes a 0.10% round-trip cost.</p>
    </section>

    <div className="str-side">
      <section className="str-panel" aria-label="What the system sees">
        <h3>{shortDate(bar[0])}: what the system sees</h3>
        <div className={`str-status ${now.tone}`}><strong>{now.label}</strong><p>{now.text}</p></div>
        <dl className="str-ohlc">{(['Open', 'High', 'Low', 'Close'] as const).map((name, i) => <div key={name}><dt>{name}</dt><dd>{(bar[i + 1] as number).toFixed(2)}</dd></div>)}</dl>
        <ul className="str-checks">{checks(bar).map(check => <li key={check.name}>
          <i className={check.pass ? 'up' : 'down'} aria-hidden="true">{check.pass ? '✓' : '✕'}</i>
          <div><span>{check.name}</span><b>{check.value}</b></div><small>{check.pass ? 'Pass' : 'Fail'}. {check.rule}</small>
        </li>)}</ul>
        <p className="str-note">Rule values use only data known before that day’s open.</p>
      </section>
      <section className="str-panel" aria-label="All trades">
        <div className="str-filter">{filters.map(([id, label]) =>
          <button key={id} aria-pressed={filter === id} onClick={() => { setFilter(id); choose(0); }}>{label}</button>)}</div>
        <div className="str-list">{shown.map((item, i) => <button key={`${item.symbol}-${item.entry_date}`} aria-current={i === at} onClick={() => choose(i)}>
          <strong>{item.symbol}</strong><span>{shortDate(item.entry_date)}</span><b className={item.ret >= 0 ? 'up' : 'down'}>{percent(item.ret, 1)}</b>
        </button>)}</div>
      </section>
    </div>
  </div>;
}
