import { useEffect, useId, useMemo, useRef, useState } from 'react';
import type { MouseEvent } from 'react';
import { API_BASE } from '../config';
import './PriceActionReplayChart.css';

type Bar = { time: string; open: number; high: number; low: number; close: number; volume: number; vwap: number | null };
type Fill = { time: string; action: 'B' | 'S' | 'C' | 'X' | 'BUY' | 'SELL'; shares: number; price: number; reference_price: number; commission_cost: number | null; shares_after: number | null; realized_pnl?: number | null };
type Mark = { time: string; shares: number | null; pnl: number | null };
type ReplayData = {
  success: boolean; error?: string; ticker: string; date: string; available_dates: string[];
  variants: Array<string | { value?: string; id?: string; label?: string }>;
  variant: string; source_label: string; is_simulated: boolean; as_of: string;
  partial: boolean; starting_equity: number | null; cost_bps: number | null; opening_shares: number | null;
  is_live?: boolean; is_paper?: boolean; fills_updated_at?: string; last_bar_end?: string;
  stale?: boolean; inventory_reconciled?: boolean; pnl_basis?: string; price_source?: string;
  market_error?: string; mark_timing?: string; chart_start?: number; chart_end?: number;
  bars: Bar[]; fills: Fill[]; marks: Mark[];
  summary: { net_pnl: number; gross_pnl: number; cost: number; fill_count: number; ending_shares: number };
};

interface Props {
  source: 'broker' | 'research';
  ticker: string;
  watchlist: string[];
  onSelectTicker: (ticker: string) => void;
  refreshKey?: number;
}

const marketTime = new Intl.DateTimeFormat('en-GB', { timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });
const minute = (time: string) => {
  const [h, m, s] = marketTime.format(new Date(time)).split(':').map(Number);
  return h * 60 + m + s / 60 - 570;
};
const timeLabel = (m: number) => `${Math.floor((m + 570) / 60).toString().padStart(2, '0')}:${Math.floor((m + 570) % 60).toString().padStart(2, '0')}`;
const money = (value: number | null | undefined) => Number.isFinite(value) ? `$${Number(value).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : '—';
const variants: Record<string, string> = { context: 'Baseline', levels: 'Support/resistance', levels_error_risk: 'Support/resistance + error risk' };
const actions = { B: { label: 'Buy to open', color: '#fb7185' }, S: { label: 'Sell to close', color: '#34d399' }, C: { label: 'Buy to cover', color: '#c4a0f4' }, X: { label: 'Sell short', color: '#fbbf24' }, BUY: { label: 'Buy (open/close unverified)', color: '#fb7185' }, SELL: { label: 'Sell (open/close unverified)', color: '#34d399' } };

function bounds(values: number[], includeZero = false): [number, number] {
  const finite = values.filter(Number.isFinite);
  if (includeZero || finite.length === 0) finite.push(0);
  const low = Math.min(...finite), high = Math.max(...finite);
  const padding = Math.max((high - low) * .12, high === low ? Math.max(Math.abs(high) * .002, .1) : .01);
  return [low - padding, high + padding];
}

export function PriceActionReplayChart({ ticker, watchlist, onSelectTicker, refreshKey, source }: Props) {
  const [date, setDate] = useState('');
  const [variant, setVariant] = useState('levels_error_risk');
  const [dates, setDates] = useState<string[]>([]);
  const [data, setData] = useState<ReplayData | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [count, setCount] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [range, setRange] = useState<[number, number]>([0, 390]);
  const [hover, setHover] = useState<number | null>(null);
  const [followLatest, setFollowLatest] = useState(true);
  const followRef = useRef(true);
  followRef.current = followLatest;
  const clip = useId().replace(/:/g, '');

  useEffect(() => {
    let controller: AbortController | null = null;
    let disposed = false;
    let fetching = false;
    setLoading(true); setData(null); setError(''); setPlaying(false); setHover(null);
    setFollowLatest(true); followRef.current = true;
    const load = (initial: boolean) => {
      if (fetching || disposed) return;
      fetching = true;
      controller = new AbortController();
      const query = new URLSearchParams({ ticker, variant, source });
      if (date) query.set('date', date);
      fetch(`${API_BASE}/api/dashboard/price_replay?${query}`, { signal: controller.signal })
      .then(async response => {
        const result: ReplayData = await response.json();
        if (disposed) return;
        if (result.available_dates?.length) setDates(result.available_dates);
        if (!response.ok || !result.success || !Array.isArray(result.bars)) throw new Error(result.error || 'No replay is available for this stock and date.');
        setError(''); setData(result);
        setCount(previous => initial || followRef.current ? result.bars.length : Math.min(previous, result.bars.length));
      }).catch(reason => {
        if (!disposed) setError(reason instanceof Error ? reason.message : 'Could not load the replay');
      }).finally(() => { fetching = false; if (!disposed) setLoading(false); });
    };
    load(true);
    const interval = source === 'broker' ? window.setInterval(() => load(false), 15000) : null;
    return () => { disposed = true; controller?.abort(); if (interval !== null) window.clearInterval(interval); };
  }, [ticker, date, variant, source, refreshKey]);

  useEffect(() => {
    if (!playing || !data) return;
    const timer = window.setInterval(() => setCount(value => Math.min(value + 1, data.bars.length)), 650 / speed);
    return () => window.clearInterval(timer);
  }, [playing, speed, data]);
  useEffect(() => { if (data && count >= data.bars.length) setPlaying(false); }, [count, data]);

  const visible = useMemo(() => {
    const bars = data?.bars.slice(0, count) || [];
    const until = data && count >= data.bars.length ? Date.parse(data.as_of) : bars.length ? Date.parse(bars[bars.length - 1].time) : -Infinity;
    return { bars, fills: data?.fills.filter(fill => Date.parse(fill.time) <= until) || [], marks: data?.marks.filter(mark => Date.parse(mark.time) <= until) || [] };
  }, [data, count]);
  const valuation = useMemo(() => {
    if (!data?.is_simulated || data.mark_timing === 'event_time_after_fill') return visible.marks;
    // Saved close marks precede next-open executions sharing that timestamp.
    // Append their cash/inventory effect so replay never pairs new holdings
    // with a pre-fill PnL (nor subtracts embedded slippage twice).
    return visible.marks.flatMap(mark => {
      const bar = visible.bars.find(item => item.time === mark.time);
      const sameTimeFills = visible.fills.filter(fill => fill.time === mark.time);
      if (!bar || mark.pnl === null || mark.shares === null || !sameTimeFills.length) return [mark];
      let cash = mark.pnl - mark.shares * bar.close;
      let shares = mark.shares;
      for (const fill of sameTimeFills) {
        if (fill.shares_after === null || fill.commission_cost === null) return [mark];
        cash -= (fill.shares_after - shares) * fill.price + fill.commission_cost;
        shares = fill.shares_after;
      }
      return [mark, { time: mark.time, shares, pnl: cash + shares * sameTimeFills.at(-1)!.reference_price }];
    });
  }, [visible, data]);
  const activeBar = visible.bars.length ? visible.bars[hover === null ? visible.bars.length - 1 : Math.min(hover, visible.bars.length - 1)] : undefined;
  const latestMark = valuation.at(-1);
  const lastShares = visible.fills.length ? visible.fills.at(-1)!.shares_after : data?.opening_shares ?? null;
  const fullRange: [number, number] = [Math.min(0, data?.chart_start ?? 0), Math.max(390, data?.chart_end ?? 390)];
  const plotRange = range[0] === 0 && range[1] === 390 ? fullRange : range;
  const width = 1200, left = 76, right = 28, plotWidth = width - left - right;
  const panels = [{ top: 28, height: 338, label: 'Price ($)' }, { top: 400, height: 82, label: 'Volume' }, { top: 513, height: 82, label: 'Position (shares)' }, { top: 626, height: 82, label: data?.is_simulated ? 'Simulated net P&L ($)' : 'P&L before fees ($)' }];
  const x = (m: number) => left + (m - plotRange[0]) / (plotRange[1] - plotRange[0]) * plotWidth;
  const priceBounds = bounds([...visible.bars.flatMap(bar => [bar.close, ...(bar.vwap === null ? [] : [bar.vwap])]), ...visible.fills.map(fill => fill.price)]);
  const shareBounds = bounds([data?.opening_shares || 0, ...visible.fills.flatMap(fill => fill.shares_after === null ? [] : [fill.shares_after])], true);
  const pnlBounds = bounds(valuation.flatMap(mark => mark.pnl === null ? [] : [mark.pnl]), true);
  const volumeMax = Math.max(1, ...visible.bars.map(bar => bar.volume));
  const domains = [priceBounds, [0, volumeMax * 1.1], shareBounds, pnlBounds];
  const y = (value: number, panel: number) => panels[panel].top + panels[panel].height * (1 - (value - domains[panel][0]) / (domains[panel][1] - domains[panel][0]));
  const path = (points: Array<[number, number | null]>, panel: number, step = false) => {
    let started = false;
    return points.map(([m, value]) => {
      if (value === null || !Number.isFinite(value)) { started = false; return ''; }
      const command = !started ? 'M' : step ? 'H' : 'L'; started = true;
      return step && command === 'H' ? `H${x(m)}V${y(value, panel)}` : `${command}${x(m)},${y(value, panel)}`;
    }).join(' ');
  };
  const sharePoints: Array<[number, number | null]> = [[fullRange[0], data?.opening_shares ?? null], ...visible.fills.map(fill => [minute(fill.time), fill.shares_after] as [number, number | null])];
  if (data && (visible.bars.length || visible.fills.length)) sharePoints.push([Math.max(minute(visible.bars.at(-1)?.time || visible.fills.at(-1)!.time), minute(visible.fills.at(-1)?.time || visible.bars.at(-1)!.time)), lastShares]);
  const step = plotRange[1] - plotRange[0] <= 150 ? 15 : plotRange[1] - plotRange[0] > 450 ? 60 : 30;
  const ticks: number[] = [];
  for (let m = Math.ceil(plotRange[0] / step) * step; m <= plotRange[1]; m += step) ticks.push(m);
  const handleHover = (event: MouseEvent<SVGSVGElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    const position = (event.clientX - rect.left) / rect.width * width;
    const target = plotRange[0] + (position - left) / plotWidth * (plotRange[1] - plotRange[0]);
    let best = 0;
    visible.bars.forEach((bar, index) => { if (Math.abs(minute(bar.time) - target) < Math.abs(minute(visible.bars[best].time) - target)) best = index; });
    setHover(best);
  };
  const zoom = (factor: number) => setRange(() => {
    const span = Math.min(fullRange[1] - fullRange[0], Math.max(30, (plotRange[1] - plotRange[0]) * factor));
    const start = Math.max(fullRange[0], Math.min(fullRange[1] - span, (plotRange[0] + plotRange[1] - span) / 2));
    return [start, start + span];
  });
  const symbols = [...new Set([ticker, ...watchlist, 'SNDK', 'TSLA', 'NVDA', 'PLTR'])];
  const variantChoices = data?.variants?.map(item => typeof item === 'string' ? item : item.id || item.value || '').filter(Boolean) || Object.keys(variants);

  return <section className="price-replay" aria-label="Price and trade replay">
    <header className="price-replay-heading">
      <div>
        <div className="price-replay-eyebrow">INTRADAY REPLAY</div>
        <div className="price-replay-price">{money(activeBar?.close)} <span>{ticker}</span></div>
        <div className="price-replay-subtitle">{data ? `${data.date} · through ${marketTime.format(new Date(data.as_of)).slice(0, 5)} ET · ${data.is_live ? 'updates automatically' : data.partial ? 'saved intraday' : 'historical'}` : 'Loading prices and fills'}</div>
      </div>
      <div className="price-replay-selectors">
        <label>Date <select aria-label="Replay date" value={date || data?.date || ''} onChange={event => setDate(event.target.value)}>
          {!dates.length && <option value="">Latest</option>}
          {date && dates.length > 0 && !dates.includes(date) && <option value={date}>{date} · no replay</option>}
          {dates.map(value => <option key={value} value={value}>{value}</option>)}
        </select></label>
        {source === 'research' && <label>Model <select aria-label="Replay model" value={variant} onChange={event => setVariant(event.target.value)}>
          {variantChoices.map(value => <option key={value} value={value}>{variants[value] || value}</option>)}
        </select></label>}
        <div className="price-replay-symbols">{symbols.map(symbol => <button key={symbol} className={ticker === symbol ? 'active' : ''} onClick={() => onSelectTicker(symbol)}>{symbol}</button>)}</div>
      </div>
    </header>
    <div className="price-replay-context">
      <span className="price-replay-source">{source === 'broker' ? data?.is_paper === false ? 'Live account fills' : 'Paper account fills' : 'Simulated fills'}</span>
      <span>{data?.source_label || (source === 'broker' ? 'Syncing account fills' : 'Saved research replay')}</span>
      {data?.is_simulated ? <span>Starting capital {money(data.starting_equity)} · Assumed cost per side {data.cost_bps} bps</span> : <span>{data?.price_source} · Refreshes every 15 seconds · Fees not included</span>}
      {data?.fills_updated_at && <span>Fills updated {marketTime.format(new Date(data.fills_updated_at))}{data.stale ? ' · waiting for update' : ''}</span>}
      {data?.last_bar_end && <span>Latest completed bar {marketTime.format(new Date(data.last_bar_end)).slice(0, 5)}</span>}
    </div>
    <div className="price-replay-toolbar">
      <div className="price-replay-buttons">
        <button disabled={!data?.bars.length || loading} className={playing ? 'active' : ''} onClick={() => { if (!data) return; setFollowLatest(false); if (count >= data.bars.length) setCount(1); setPlaying(!playing); }}>{playing ? 'Pause' : source === 'broker' ? 'Play' : 'Play'}</button>
        <button disabled={!data?.bars.length || loading} onClick={() => { setFollowLatest(false); setPlaying(false); setCount(1); setRange([0, 390]); setHover(null); }}>Restart</button>
        {source === 'broker' && <button className={followLatest ? 'active' : ''} disabled={!data} onClick={() => { setFollowLatest(true); setPlaying(false); setCount(data?.bars.length || 0); setHover(null); }}>Follow latest</button>}
        {[1, 2, 5, 10].map(value => <button key={value} aria-label={`${value}x playback speed`} className={speed === value ? 'active' : ''} onClick={() => setSpeed(value)}>{value}x</button>)}
      </div>
      <div className="price-replay-buttons">
        {([{ label: 'Full day', range: [0, 390] }, { label: 'Morning', range: [0, 150] }, { label: 'Midday', range: [150, 270] }, { label: 'Close', range: [270, 390] }] as Array<{ label: string; range: [number, number] }>).map(item => <button key={item.label} className={range[0] === item.range[0] && range[1] === item.range[1] ? 'active' : ''} onClick={() => setRange(item.range)}>{item.label}</button>)}
        <button aria-label="Zoom in on the chart" onClick={() => zoom(.65)}>Zoom in</button>
        <button aria-label="Zoom out of the chart" onClick={() => zoom(1.5)}>Zoom out</button>
      </div>
    </div>
    {loading ? <div className="price-replay-message" role="status">Loading {ticker} prices and trades…</div> : !data && error ? <div className="price-replay-message error" role="status">{error}{source === 'broker' && ' · Retrying in 15 seconds'}</div> : data && <>
      {(error || data.market_error || data.stale) && <div role="status" className="price-replay-footnote">{error || data.market_error || 'Showing the last successful update while waiting for the broker.'}</div>}
      {!data.bars.length && <div role="status" className="price-replay-footnote">No completed price bars for this day. Fills are shown at their actual times.</div>}
      {data.inventory_reconciled === false && <div role="status" className="price-replay-footnote">Positions are not reconciled yet, so open/close labels, positions and P&L show —.</div>}
      <div className="price-replay-readout">
        <span>Time (ET) <b>{activeBar ? marketTime.format(new Date(activeBar.time)).slice(0, 5) : '—'}</b></span>
        <span>Price <b>{money(activeBar?.close)}</b></span><span>Average price <b>{money(activeBar?.vwap)}</b></span>
        <span>Bar volume <b>{activeBar?.volume.toLocaleString() ?? '—'}</b></span>
        <span>Position <b>{lastShares === null ? '—' : `${lastShares} shares`}</b></span>
        <span>{data.is_simulated ? 'Simulated net P&L' : 'P&L before fees'} <b style={{ color: (latestMark?.pnl ?? 0) >= 0 ? '#34d399' : '#fb7185' }}>{money(latestMark?.pnl)}</b></span>
      </div>
      <div className="price-replay-legend"><span style={{ color: '#38bdf8' }}>━ Price</span><span style={{ color: '#e9ad54' }}>━ Average price (from bars)</span>{Object.entries(actions).filter(([key]) => key.length === 1 || data.inventory_reconciled === false).map(([key, value]) => <span key={key} style={{ color: value.color }}>{key} · {value.label}</span>)}<span>Numbers on markers are shares</span></div>
      <div className="price-replay-canvas">
        <svg viewBox={`0 0 ${width} 744`} role="img" aria-label={`${ticker} price, volume, position and P&L`} onMouseMove={handleHover} onMouseLeave={() => setHover(null)}>
          <defs>{panels.map((panel, i) => <clipPath id={`${clip}-${i}`} key={i}><rect x={left} y={panel.top - 8} width={plotWidth} height={panel.height + 16} /></clipPath>)}</defs>
          {panels.map((panel, index) => <g key={panel.label}>
            <rect x={left} y={panel.top} width={plotWidth} height={panel.height} fill={index % 2 ? '#0d1520' : '#0b121c'} stroke="#263244" />
            <text x={left} y={panel.top - 10} fill="#94a3b8" fontSize="11">{panel.label}</text>
            {[0, .5, 1].map(fraction => { const value = domains[index][0] + fraction * (domains[index][1] - domains[index][0]); const py = y(value, index); return <g key={fraction}><line x1={left} x2={width - right} y1={py} y2={py} stroke="#202b3b" /><text x={left - 9} y={py + 4} textAnchor="end" fill="#94a3b8" fontSize="11">{index === 1 ? `${(value / 1000).toFixed(0)}k` : index === 2 ? value.toFixed(0) : value.toFixed(2)}</text></g>; })}
            {ticks.map(tick => <line key={tick} x1={x(tick)} x2={x(tick)} y1={panel.top} y2={panel.top + panel.height} stroke="#1b2635" />)}
          </g>)}
          <g clipPath={`url(#${clip}-0)`}>
            <path data-testid="replay-price-line" d={path(visible.bars.map(bar => [minute(bar.time), bar.close]), 0)} fill="none" stroke="#38bdf8" strokeWidth="2" vectorEffect="non-scaling-stroke" />
            <path d={path(visible.bars.map(bar => [minute(bar.time), bar.vwap]), 0)} fill="none" stroke="#e9ad54" strokeWidth="1.6" vectorEffect="non-scaling-stroke" />
            {visible.fills.map((fill, index) => {
              const px = x(minute(fill.time)), py = y(fill.price, 0), up = fill.action === 'B' || fill.action === 'C' || fill.action === 'BUY';
              const size = Math.min(8, 4 + Math.sqrt(fill.shares) / 2), color = actions[fill.action].color;
              const sameTime = visible.fills.slice(0, index).filter(other => other.time === fill.time).length;
              return <g key={`${fill.time}-${index}`} data-testid="replay-fill" tabIndex={0} role="img" aria-label={`${marketTime.format(new Date(fill.time))} ${actions[fill.action].label} ${fill.shares} shares ${money(fill.price)}`}>
                <title>{`${ticker} · ${marketTime.format(new Date(fill.time))} · ${actions[fill.action].label} ${fill.shares} shares @ ${money(fill.price)} · Position after fill: ${fill.shares_after ?? 'unverified'} shares`}</title>
                <path d={up ? `M${px},${py-size}L${px-size},${py+size}L${px+size},${py+size}Z` : `M${px},${py+size}L${px-size},${py-size}L${px+size},${py-size}Z`} fill={color} />
                <text x={px} y={py + (up ? -12 : 19) + (up ? -1 : 1) * sameTime * 11} textAnchor="middle" fontSize="10" fontWeight="700" fill={color}>{fill.action}{fill.shares}</text>
              </g>;
            })}
          </g>
          <g clipPath={`url(#${clip}-1)`}>{visible.bars.map(bar => { const barWidth = Math.min(30, plotWidth * 4 / (plotRange[1] - plotRange[0])); return <rect key={bar.time} x={x(minute(bar.time)) - barWidth / 2} y={y(bar.volume, 1)} width={barWidth} height={y(0, 1) - y(bar.volume, 1)} fill={bar.close >= bar.open ? '#29b991' : '#e25876'} />; })}</g>
          <g clipPath={`url(#${clip}-2)`}><line x1={left} x2={width - right} y1={y(0, 2)} y2={y(0, 2)} stroke="#536172" /><path d={path(sharePoints, 2, true)} fill="none" stroke="#b5a0ea" strokeWidth="1.8" /></g>
          <g clipPath={`url(#${clip}-3)`}><line x1={left} x2={width - right} y1={y(0, 3)} y2={y(0, 3)} stroke="#536172" /><path d={path(valuation.map(mark => [minute(mark.time), mark.pnl]), 3)} fill="none" stroke="#36bca9" strokeWidth="1.8" /></g>
          {hover !== null && activeBar && minute(activeBar.time) >= plotRange[0] && minute(activeBar.time) <= plotRange[1] && panels.map(panel => <line key={panel.top} x1={x(minute(activeBar.time))} x2={x(minute(activeBar.time))} y1={panel.top} y2={panel.top + panel.height} stroke="#8a9bb0" strokeDasharray="4 4" pointerEvents="none" />)}
          {ticks.map(tick => <text key={tick} x={x(tick)} y={733} textAnchor="middle" fill="#94a3b8" fontSize="12">{timeLabel(tick)}</text>)}
        </svg>
      </div>
      <div className="price-replay-seek"><span>{count} / {data.bars.length} bars</span><input aria-label="Replay progress" type="range" min={1} max={Math.max(1, data.bars.length)} disabled={!data.bars.length} value={Math.max(1, count)} onChange={event => { setFollowLatest(false); setPlaying(false); setCount(Number(event.target.value)); setHover(null); }} /><span>{visible.fills.length} fills</span></div>
      <div className="price-replay-footnote">{data.is_simulated ? 'Simulation based on completed-bar closing prices. Net P&L includes the assumed cost.' : `${data.pnl_basis || ''}. Fills come from the broker record. Open positions are valued at the latest price. This is not total account equity.`}</div>
      <details className="price-replay-fills" open><summary>{ticker} · {data.date} · Fills</summary><div>
        <table><thead><tr><th>Time (ET)</th><th>Stock</th><th>Action</th><th>Shares</th><th>Price</th><th>Position after</th><th>Realized P&amp;L before fees (FIFO)</th></tr></thead><tbody>
          {visible.fills.map((fill, index) => <tr key={`${fill.time}-${index}`}><td>{marketTime.format(new Date(fill.time))}</td><td>{ticker}</td><td style={{ color: actions[fill.action].color }}>{fill.action} · {actions[fill.action].label}</td><td>{fill.shares}</td><td>{money(fill.price)}</td><td>{fill.shares_after ?? '—'}</td><td>{money(fill.realized_pnl)}</td></tr>)}
          {!visible.fills.length && <tr><td colSpan={7}>No fills in this part of the replay.</td></tr>}
        </tbody></table>
      </div></details>
    </>}
  </section>;
}
