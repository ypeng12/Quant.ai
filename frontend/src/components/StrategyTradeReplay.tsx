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
const fullDate = (value: string) => new Date(`${value}T12:00:00Z`).toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
const id = (trade: Trade) => `${trade.symbol}-${trade.entry_date}`;
/** symbol -> session -> [time in New York, headline, source] */
interface News { news: Record<string, Record<string, [string, string, string][]>>; earnings: Record<string, string[]> }
const openReturn = (trade: Trade, bar: Bar) => -(bar[4] / trade.entry_px - 1) * 100;
const held = (trade: Trade, bar: Bar) => bar[0] >= trade.entry_date && bar[0] <= trade.exit_date;

interface Series {
  candles: ISeriesApi<'Candlestick'>;
  volume: ISeriesApi<'Histogram'>;
  rank: ISeriesApi<'Line'>;
  half: ISeriesApi<'Line'>;
  pnl: ISeriesApi<'Histogram'>;
}

const NO_DAYS: string[] = [];

function ReplayChart({ trade, count, earnings, onInspect, onPick }: { trade: Trade; count: number; earnings: string[]; onInspect: (index: number | null) => void; onPick: (index: number) => void }) {
  const box = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const series = useRef<Series | null>(null);
  const inspect = useRef(onInspect);
  const pick = useRef(onPick);
  useEffect(() => { inspect.current = onInspect; pick.current = onPick; }, [onInspect, onPick]);

  useEffect(() => {
    if (!box.current) return;
    const created = createChart(box.current, {
      autoSize: true,
      layout: { background: { color: 'transparent' }, textColor: '#9db0c1' },
      grid: { vertLines: { visible: false }, horzLines: { color: '#182433' } },
      rightPriceScale: { borderColor: '#2a3a4d', scaleMargins: { top: 0.05, bottom: 0.47 } },
      timeScale: { borderColor: '#2a3a4d', rightOffset: 5 },
      localization: { locale: 'en-US', dateFormat: 'MMM dd, yyyy' },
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
    created.subscribeClick(event => {
      const index = event.time ? trade.bars.findIndex(bar => bar[0] === event.time) : -1;
      if (index >= 0) pick.current(index);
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
    seen.forEach(bar => {
      const trading = bar[0] === trade.entry_date || bar[0] === trade.exit_date;
      if (earnings.includes(bar[0])) markers.push({ time: bar[0], position: 'aboveBar', shape: 'square', color: '#c084fc', text: 'Earnings' });
      if (bar[9] & 1 && !trading) markers.push({ time: bar[0], position: 'belowBar', shape: 'circle', color: '#8fa3b8', size: 0.4 });
    });
    if (seen.some(bar => bar[0] === trade.entry_date)) markers.push({ time: trade.entry_date, position: 'aboveBar', shape: 'arrowDown', color: '#f5a524', text: `Sold short $${trade.entry_px.toFixed(2)}` });
    if (seen.some(bar => bar[0] === trade.exit_date)) markers.push({ time: trade.exit_date, position: 'belowBar', shape: 'arrowUp', color: '#5aa9f5', text: `Bought back $${trade.exit_px.toFixed(2)}` });
    target.candles.setMarkers(markers.sort((a, b) => String(a.time).localeCompare(String(b.time))));
    chart.current?.timeScale().fitContent();
  }, [trade, count, earnings]);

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

/** Weekdays of each month of the simulation. A coloured day has trades that started on it. */
function TradeCalendar({ trades, all, selected, onSelect }: { trades: Trade[]; all: Trade[]; selected: string; onSelect: (day: string) => void }) {
  const byDay = new Map<string, Trade[]>();
  trades.forEach(trade => byDay.set(trade.entry_date, [...(byDay.get(trade.entry_date) ?? []), trade]));
  const months = [...new Set(all.map(trade => trade.entry_date.slice(0, 7)))].sort();
  return <div className="str-calendar">{months.map(month => {
    const [year, number] = month.split('-').map(Number);
    const days = new Date(Date.UTC(year, number, 0)).getUTCDate();
    const weekdays = Array.from({ length: days }, (_, i) => i + 1)
      .map(day => ({ day, week: new Date(Date.UTC(year, number - 1, day)).getUTCDay() })).filter(item => item.week > 0 && item.week < 6);
    return <div key={month} className="str-month">
      <h3>{new Date(Date.UTC(year, number - 1, 15)).toLocaleDateString('en-US', { month: 'long', year: 'numeric', timeZone: 'UTC' })}</h3>
      <div>{weekdays.map(({ day, week }, i) => {
        const date = `${month}-${String(day).padStart(2, '0')}`;
        const found = byDay.get(date);
        const style = i === 0 ? { gridColumnStart: week } : undefined;
        if (!found) return <span key={day} style={style}>{day}</span>;
        const profit = found.reduce((sum, trade) => sum + trade.pnl, 0);
        return <button key={day} style={style} className={profit >= 0 ? 'win' : 'loss'} aria-pressed={date === selected} onClick={() => onSelect(date)}
          title={`${fullDate(date)}: ${found.map(trade => `${trade.symbol} ${percent(trade.ret, 1)}`).join(', ')}`}
          aria-label={`${fullDate(date)}, ${found.length} ${found.length === 1 ? 'trade' : 'trades'}, ${dollars(profit)}`}>{day}</button>;
      })}</div>
    </div>;
  })}</div>;
}

export function StrategyTradeReplay() {
  const [trades, setTrades] = useState<Trade[]>([]);
  const [failed, setFailed] = useState(false);
  const [news, setNews] = useState<News | null>(null);
  const [selected, setSelected] = useState('');
  const [query, setQuery] = useState('');
  const [pinned, setPinned] = useState<number | null>(null);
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
    fetch(`${API_BASE}/charts/strategy_news.json`, { signal: controller.signal })
      .then(response => { if (!response.ok) throw new Error(String(response.status)); return response.json() as Promise<News>; })
      .then(setNews).catch(() => undefined);
    return () => controller.abort();
  }, []);

  const wanted = query.trim().toUpperCase();
  const shown = useMemo(() => trades.filter(trade => trade.symbol.startsWith(wanted)
    && (filter === 'all' || (filter === 'wins' ? trade.ret > 0 : trade.ret <= 0))), [trades, filter, wanted]);
  const trade = shown.find(item => id(item) === selected) ?? shown[0] ?? trades.find(item => id(item) === selected) ?? trades[0];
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

  const choose = (next: Trade) => { setSelected(id(next)); setCount(null); setPlaying(false); setHover(null); setPinned(null); };
  const entryAt = trade.bars.findIndex(bar => bar[0] === trade.entry_date);
  const play = () => {
    if (running) { setPlaying(false); return; }
    if (visible >= total) setCount(Math.max(1, entryAt - 8));
    setHover(null);
    setPinned(null);
    setPlaying(true);
  };
  // With the full chart open, start on the entry day, because that is the decision to explain.
  const day = hover !== null && hover < visible ? hover : pinned !== null && pinned < visible ? pinned : count === null ? entryAt : visible - 1;
  const bar = trade.bars[day];
  const now = status(trade, day);
  const today = news?.news[trade.symbol]?.[bar[0]] ?? [];
  const spread = Boolean(wanted) || filter === 'losses';
  const list = spread ? shown : shown.filter(item => item.entry_date === trade.entry_date);
  const wins = trades.filter(item => item.ret > 0).length;
  const filters = [['all', `All ${trades.length}`], ['wins', `Wins ${wins}`], ['losses', `Losses ${trades.length - wins}`]] as const;

  return <>
    <section className="str-find" aria-label="Find a trade">
      <div className="str-find-top">
        <h2>Pick a day or a stock</h2>
        <input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="Find a stock, such as SNDK" aria-label="Find a stock" list="str-symbols" />
        <datalist id="str-symbols">{[...new Set(trades.map(item => item.symbol))].sort().map(symbol => <option key={symbol} value={symbol} />)}</datalist>
        <div className="str-filter">{filters.map(([key, label]) => <button key={key} aria-pressed={filter === key} onClick={() => setFilter(key)}>{label}</button>)}</div>
      </div>
      <TradeCalendar trades={shown} all={trades} selected={trade.entry_date}
        onSelect={date => { const first = shown.find(item => item.entry_date === date); if (first) choose(first); }} />
      <p className="str-note">Trades that started on a green day made money in total. On a red day, they lost money. Other days had no new trade.</p>
      <div className="str-chips">
        <span>{!shown.length ? 'No trade matches.' : wanted ? `${shown.length} ${shown.length === 1 ? 'trade' : 'trades'} found` : spread ? `${shown.length} losing trades` : `Started ${fullDate(trade.entry_date)}`}</span>
        {list.map(item => <button key={id(item)} aria-pressed={id(item) === id(trade)} onClick={() => choose(item)}>
          <strong>{item.symbol}</strong>{spread && shortDate(item.entry_date)}<b className={item.ret >= 0 ? 'up' : 'down'}>{percent(item.ret, 1)}</b>
        </button>)}
      </div>
    </section>

    <div className="str">
      <section className="str-main" aria-label="Selected trade">
        <div className="str-head">
          <h2>{trade.symbol} <em className={trade.ret >= 0 ? 'up' : 'down'}>{percent(trade.ret)}</em></h2>
          <p>Sold short <b>{fullDate(trade.entry_date)}</b>. Bought back <b>{fullDate(trade.exit_date)}</b>.</p>
        </div>
        <dl className="str-stats">
          <div><dt>Profit or loss</dt><dd className={trade.pnl >= 0 ? 'up' : 'down'}>{dollars(trade.pnl)}</dd></div>
          <div><dt>Sold at</dt><dd>${trade.entry_px.toFixed(2)}</dd></div>
          <div><dt>Bought back at</dt><dd>${trade.exit_px.toFixed(2)}</dd></div>
          <div><dt>Position size</dt><dd>${trade.notional.toLocaleString('en-US')}</dd></div>
        </dl>
        <div className="str-play">
          <button className="primary" onClick={play}>{running ? 'Pause' : 'Play day by day'}</button>
          <select value={speed} aria-label="Playback speed" onChange={event => setSpeed(Number(event.target.value))}>{[1, 2, 5].map(value => <option key={value} value={value}>{value}x speed</option>)}</select>
          <input type="range" min={1} max={total} value={visible} aria-label="Replay day" aria-valuetext={fullDate(trade.bars[visible - 1][0])}
            onChange={event => { setPlaying(false); setHover(null); setPinned(null); setCount(Number(event.target.value)); }} />
          <output>{fullDate(trade.bars[visible - 1][0])}</output>
          <button onClick={() => { setPlaying(false); setCount(null); setPinned(null); }} disabled={count === null}>Show all</button>
        </div>
        <ReplayChart key={id(trade)} trade={trade} count={visible} earnings={news?.earnings[trade.symbol] ?? NO_DAYS} onInspect={setHover} onPick={setPinned} />
        <p className="str-note">Point to a candle to inspect that day, or click it to keep that day open. Green candles rose and red candles fell. A grey dot marks a morning with company news, and a purple square marks an earnings release. Historical simulation from $100,000 on June 1, 2026, with a 0.10% round-trip cost; not account trades.</p>
      </section>

      <div className="str-side">
        <section className="str-panel" aria-label="Selected day">
          <h3>{fullDate(bar[0])}</h3>
          <div className={`str-status ${now.tone}`}><strong>{now.label}</strong><p>{now.text}</p></div>
          <dl className="str-ohlc">{(['Open', 'High', 'Low', 'Close'] as const).map((name, i) => <div key={name}><dt>{name}</dt><dd>{(bar[i + 1] as number).toFixed(2)}</dd></div>)}</dl>
        </section>
        <section className="str-panel" aria-label="News">
          <h3>{trade.symbol} news before the open</h3>
          {news?.earnings[trade.symbol]?.includes(bar[0]) && <p className="str-earn">The market reacted to an earnings release on this day.</p>}
          {today.length ? <ul className="str-news">{today.map(([at, headline, source]) => <li key={at + headline}>
            <p>{headline}</p><small>{source}, {shortDate(at.slice(0, 10))} at {at.slice(11)} ET</small></li>)}</ul>
            : <p className="str-none">{news ? 'No company news that morning.' : 'News is not available.'}</p>}
        </section>
        <section className="str-panel" aria-label="What the system checks">
          <h3>What the system checks</h3>
          <ul className="str-checks">{checks(bar).map(check => <li key={check.name}>
            <i className={check.pass ? 'up' : 'down'} aria-hidden="true">{check.pass ? '✓' : '✕'}</i>
            <div><span>{check.name}</span><b>{check.value}</b></div><small>{check.pass ? 'Pass' : 'Fail'}. {check.rule}</small>
          </li>)}</ul>
          <p className="str-note">Rule values use only data known before that day’s open.</p>
        </section>
      </div>
    </div>
  </>;
}
