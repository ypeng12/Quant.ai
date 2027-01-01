import { useEffect, useState } from 'react';
import { API_BASE } from '../config';
import type { Watch } from './NewsNowPanel';
import './LiveStrategyPanel.css';

interface Position { ticker: string; shares: number; current_price: number; avg_entry_price: number }
interface Order { order_id: string; ticker: string; side: string; position_intent?: string; status: string; filled_qty: number; filled_avg_price: number | null; time: string }
interface Status {
  is_running: boolean;
  is_market_open: boolean;
  execution_connection?: { is_paper?: boolean };
  quant_policy?: {
    state?: string;
    strategy?: string;
    reason?: string;
    next_open?: string;
    inventory?: Position[];
    engine?: { state?: string; history_sessions?: number; history_needed?: number; today_s10r?: string[] | null };
    detail?: { today_signals?: string[]; signals_ready?: boolean; entry_dates?: Record<string, string | null> };
  };
  orders?: Order[];
}

// The first session on which the Paper account trades this strategy.
const FIRST_SESSION = '2026-12-21';
const ACTIONS: Record<string, string> = { sell_to_open: 'Sell short', buy_to_close: 'Cover short', buy_to_open: 'Buy', sell_to_close: 'Sell' };
const signedPercent = (value: number) => `${value > 0 ? '+' : ''}${value.toFixed(1)}%`;

function nextOpen(value?: string): string {
  const parsed = value ? new Date(value.replace(' ', 'T')) : null;
  if (!parsed || Number.isNaN(parsed.getTime())) return 'the next session';
  return `${parsed.toLocaleDateString('en-US', { timeZone: 'America/New_York', weekday: 'long', month: 'long', day: 'numeric' })} at 9:30 ET`;
}

export function LiveStrategyPanel({ onOpenAccount, onOpenNews }: { onOpenAccount: () => void; onOpenNews: () => void }) {
  const [status, setStatus] = useState<Status | null>(null);
  const [watch, setWatch] = useState<Watch | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const load = () => fetch(`${API_BASE}/api/live/status`, { signal: controller.signal })
      .then(response => { if (!response.ok) throw new Error(String(response.status)); return response.json() as Promise<{ status: Status }>; })
      .then(result => { setStatus(result.status); setFailed(false); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    const loadWatch = () => fetch(`${API_BASE}/api/strategy/watch`, { signal: controller.signal })
      .then(response => { if (!response.ok) throw new Error(String(response.status)); return response.json() as Promise<Watch>; })
      .then(setWatch).catch(() => undefined);
    const loadAll = () => { void load(); void loadWatch(); };
    loadAll();
    const timer = window.setInterval(loadAll, 30000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, []);

  if (!status) return <section className="live-now" aria-label="Live now"><p role="status">{failed ? 'The live status is not available right now.' : 'Loading the live status…'}</p></section>;

  const policy = status.quant_policy ?? {};
  // Show this strategy's state only when the account really runs it.
  if (policy.strategy && !policy.strategy.startsWith('s610_s10r_')) return null;
  const now = new Date().toLocaleString('sv-SE', { timeZone: 'America/New_York' });
  // After the close, today's signals are history. Show the stocks for the next open instead.
  const decided = policy.detail?.signals_ready ? policy.detail.today_signals ?? [] : policy.engine?.today_s10r ?? null;
  const signals = now.slice(11) < '16:00' && (status.is_market_open || decided?.length) ? decided : null;
  const warming = policy.engine?.state === 'warming' || policy.engine?.state === 'starting';
  // This panel covers this strategy only. The account page lists every position and fill, including older ones.
  const entries = policy.detail?.entry_dates;
  const positions = (policy.inventory ?? []).filter(position => position.shares !== 0
    && (entries?.[position.ticker] ? entries[position.ticker]! >= FIRST_SESSION : now >= `${FIRST_SESSION} 10:00`));
  // It first buys stocks back at its fifth session, December 28. Earlier covers close trades of the previous strategy.
  const orders = (status.orders ?? []).filter(order => order.status === 'filled' && order.filled_avg_price
    && (order.position_intent === 'sell_to_open' ? order.time >= FIRST_SESSION : order.time >= '2026-12-28')).slice()
    .sort((a, b) => b.time.localeCompare(a.time)).slice(0, 4);
  const candidates = (watch?.candidates ?? []).slice(0, 4);
  const news = (watch?.news ?? []).slice(0, 4);
  const headline = !status.is_running ? 'Trading is paused' : status.is_market_open ? 'Trading now' : 'Ready for the next open';

  return <section className="live-now" aria-label="Live now">
    <header>
      <div>
        <p className="live-eyebrow">Live now · {status.execution_connection?.is_paper === false ? 'Live account' : 'Paper account'}</p>
        <h2><i className={status.is_running ? 'on' : ''} aria-hidden="true" />{headline}</h2>
      </div>
      <div className="live-actions"><button onClick={onOpenNews}>See news and next candidates</button><button className="second" onClick={onOpenAccount}>Open account</button></div>
    </header>
    {failed && <p role="status" className="live-note">The last update failed. These values may be out of date.</p>}
    <div className="live-grid">
      <div>
        <h3>{signals?.length ? 'Today’s signals' : 'Next candidates'}</h3>
        {signals?.length ? <ul>{signals.map(symbol => <li key={symbol}><strong>{symbol}</strong><span>Sell short at the open</span></li>)}</ul>
          : candidates.length ? <ul>{candidates.map(item => <li key={item.symbol}><strong>{item.symbol}</strong><span>{signedPercent(item.gain3_pct)} in 3 days vs SPY</span><b className={item.passed === 5 ? 'up' : 'wait'}>{item.passed} of 5 rules</b></li>)}</ul>
            : warming && <p>Reading recent news: {policy.engine?.history_sessions ?? 0} of {policy.engine?.history_needed ?? 60} sessions done.</p>}
        <p className="live-note">{signals ? signals.length ? '' : 'No stock passes every rule today.'
          : status.is_market_open ? 'Signals are not ready, so no new trades are opened.' : `The final check runs shortly before ${nextOpen(policy.next_open)}.`}</p>
      </div>
      <div>
        <h3>Latest company news</h3>
        {news.length ? <ul>{news.map((item, i) => <li key={`${item.time}-${i}`}><strong>{item.symbols.join(', ')}</strong><span>{item.headline}</span></li>)}</ul> : <p>Loading the latest news…</p>}
      </div>
      <div>
        <h3>This strategy’s trades</h3>
        {positions.length > 0 && <ul>{positions.map(position => {
          const gain = (position.current_price / position.avg_entry_price - 1) * 100 * Math.sign(position.shares);
          return <li key={position.ticker}><strong>{position.ticker}</strong><span>{position.shares < 0 ? 'Short' : 'Long'} {Math.abs(position.shares)} shares</span><b className={gain >= 0 ? 'up' : 'down'}>{signedPercent(gain)}</b></li>;
        })}</ul>}
        {orders.length > 0 && <ul>{orders.map(order => <li key={order.order_id}>
          <strong>{order.ticker}</strong><span>{ACTIONS[order.position_intent ?? ''] ?? (order.side === 'buy' ? 'Buy' : 'Sell')} {order.filled_qty} at ${Number(order.filled_avg_price).toFixed(2)}</span><small>{order.time.slice(5, 16)}</small>
        </li>)}</ul>}
        {now < FIRST_SESSION ? <p>It starts trading the Paper account on Monday, December 21.</p> : !positions.length && !orders.length && <p>No open trades.</p>}
        <p className="live-note">The account page lists every position, including those of earlier strategies.</p>
      </div>
    </div>
  </section>;
}
