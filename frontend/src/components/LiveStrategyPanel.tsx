import { useEffect, useState } from 'react';
import { API_BASE } from '../config';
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
    detail?: { today_signals?: string[]; signals_ready?: boolean };
  };
  orders?: Order[];
}

// The first session on which the Paper account trades this strategy.
const FIRST_SESSION = '2026-12-21';
const ACTIONS: Record<string, string> = { sell_to_open: 'Sell short', buy_to_close: 'Cover short', buy_to_open: 'Buy', sell_to_close: 'Sell' };
const percent = (value: number) => `${value > 0 ? '+' : ''}${value.toFixed(1)}%`;

function nextOpen(value?: string): string {
  const parsed = value ? new Date(value.replace(' ', 'T')) : null;
  if (!parsed || Number.isNaN(parsed.getTime())) return 'the next session';
  return `${parsed.toLocaleDateString('en-US', { timeZone: 'America/New_York', weekday: 'long', month: 'long', day: 'numeric' })} at 9:30 ET`;
}

export function LiveStrategyPanel({ onOpenAccount }: { onOpenAccount: () => void }) {
  const [status, setStatus] = useState<Status | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const load = () => fetch(`${API_BASE}/api/live/status`, { signal: controller.signal })
      .then(response => { if (!response.ok) throw new Error(String(response.status)); return response.json() as Promise<{ status: Status }>; })
      .then(result => { setStatus(result.status); setFailed(false); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    void load();
    const timer = window.setInterval(load, 30000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, []);

  if (!status) return <section className="live-now" aria-label="Live now"><p role="status">{failed ? 'The live status is not available right now.' : 'Loading the live status…'}</p></section>;

  const policy = status.quant_policy ?? {};
  // Show this strategy's state only when the account really runs it.
  if (policy.strategy && policy.strategy !== 's610_s10r_v1') return null;
  const today = new Date().toLocaleDateString('sv-SE', { timeZone: 'America/New_York' });
  const signals = policy.detail?.signals_ready ? policy.detail.today_signals ?? [] : policy.engine?.today_s10r ?? null;
  const warming = policy.engine?.state === 'warming' || policy.engine?.state === 'starting';
  const positions = (policy.inventory ?? []).filter(position => position.shares !== 0);
  const orders = (status.orders ?? []).filter(order => order.status === 'filled' && order.filled_avg_price).slice()
    .sort((a, b) => b.time.localeCompare(a.time)).slice(0, 6);
  const headline = !status.is_running ? 'Trading is paused' : status.is_market_open ? 'Trading now' : 'Ready for the next open';

  return <section className="live-now" aria-label="Live now">
    <header>
      <div>
        <p className="live-eyebrow">Live now · {status.execution_connection?.is_paper === false ? 'Live account' : 'Paper account'}</p>
        <h2><i className={status.is_running ? 'on' : ''} aria-hidden="true" />{headline}</h2>
      </div>
      <button onClick={onOpenAccount}>Open account and controls</button>
    </header>
    {failed && <p role="status" className="live-note">The last update failed. These values may be out of date.</p>}
    <div className="live-grid">
      <div>
        <h3>Today’s signals</h3>
        {signals?.length ? <ul>{signals.map(symbol => <li key={symbol}><strong>{symbol}</strong><span>Sell short at the open</span></li>)}</ul>
          : <p>{signals ? 'No stock passes every rule today.'
            : status.is_market_open ? 'Signals are not ready, so no new trades are opened.'
              : `The next signals are computed shortly before ${nextOpen(policy.next_open)}.`}</p>}
        {signals === null && warming && <p className="live-note">Reading recent news: {policy.engine?.history_sessions ?? 0} of {policy.engine?.history_needed ?? 60} sessions done.</p>}
      </div>
      <div>
        <h3>Open positions</h3>
        {positions.length ? <ul>{positions.map(position => {
          const gain = (position.current_price / position.avg_entry_price - 1) * 100 * Math.sign(position.shares);
          return <li key={position.ticker}><strong>{position.ticker}</strong><span>{position.shares < 0 ? 'Short' : 'Long'} {Math.abs(position.shares)} shares</span><b className={gain >= 0 ? 'up' : 'down'}>{percent(gain)}</b></li>;
        })}</ul> : <p>No open positions.</p>}
        {positions.length > 0 && today < FIRST_SESSION && <p className="live-note">Opened by an earlier strategy. They are due to close when this strategy starts on December 21.</p>}
      </div>
      <div>
        <h3>Latest fills</h3>
        {orders.length ? <ul>{orders.map(order => <li key={order.order_id}>
          <strong>{order.ticker}</strong><span>{ACTIONS[order.position_intent ?? ''] ?? (order.side === 'buy' ? 'Buy' : 'Sell')} {order.filled_qty} at ${Number(order.filled_avg_price).toFixed(2)}</span><small>{order.time.slice(5, 16)}</small>
        </li>)}</ul> : <p>No recent fills.</p>}
      </div>
    </div>
  </section>;
}
