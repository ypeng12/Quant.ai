import { Fragment, useEffect, useState } from 'react';
import { API_BASE } from '../config';
import './NewsNowPanel.css';

interface NewsItem { time: string; headline: string; source: string; symbols: string[]; score_pct: number | null }
interface Earnings { symbol: string; time: string; session: string | null; move_pct: number | null }
interface Candidate {
  symbol: string; close: number; gain3_pct: number; sentiment_rank: number; below_high_pct: number | null;
  sentiment_ok: boolean; room_ok: boolean; news_ok: boolean; earnings_ok: boolean; passed: number; headlines: string[];
}
export interface Watch {
  state: string; updated_at?: string; target_session?: string; close_date?: string; news: NewsItem[]; earnings: Earnings[] | null; candidates: Candidate[] | null;
  history_sessions?: number; history_needed?: number;
}

const ET = 'America/New_York';
const longDate = (value: string) => new Date(`${value}T12:00:00Z`).toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric', timeZone: 'UTC' });
const stamp = (value: string) => new Date(value).toLocaleString('en-US', { timeZone: ET, month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
const signed = (value: number, digits: number) => `${value > 0 ? '+' : ''}${value.toFixed(digits)}%`;
const MISSING: [keyof Candidate, string][] = [['news_ok', 'fresh news'], ['sentiment_ok', 'higher sentiment'], ['room_ok', 'a price further below its high'], ['earnings_ok', 'distance from its earnings release']];

function Mark({ ok, children }: { ok: boolean; children: React.ReactNode }) {
  return <span className="nn-mark"><i className={ok ? 'up' : 'down'} aria-label={ok ? 'Pass' : 'Fail'}>{ok ? '✓' : '✕'}</i>{children}</span>;
}

export function NewsNowPanel() {
  const [watch, setWatch] = useState<Watch | null>(null);
  const [failed, setFailed] = useState(false);
  const [query, setQuery] = useState('');
  const [all, setAll] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const load = () => fetch(`${API_BASE}/api/strategy/watch`, { signal: controller.signal })
      .then(response => { if (!response.ok) throw new Error(String(response.status)); return response.json() as Promise<Watch>; })
      .then(result => { setWatch(result); setFailed(false); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    void load();
    const timer = window.setInterval(load, 20000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, []);

  const wanted = query.trim().toUpperCase();
  const news = (watch?.news ?? []).filter(item => !wanted || item.symbols.some(symbol => symbol.startsWith(wanted)));
  const candidates = (watch?.candidates ?? []).filter(item => !wanted || item.symbol.startsWith(wanted));
  const earnings = (watch?.earnings ?? []).filter(item => !wanted || item.symbol.startsWith(wanted));
  const widest = Math.max(5, ...earnings.map(item => Math.abs(item.move_pct ?? 0)));
  const shown = all || wanted ? candidates : candidates.slice(0, 10);

  return <div className="nn">
    <header>
      <div>
        <h1>News Now</h1>
        <p>{watch?.updated_at ? `Updated ${stamp(watch.updated_at)} ET. Refreshes every minute.` : failed ? 'The news is not available right now.' : 'Loading the latest news…'}
          {failed && watch?.updated_at && ' The last update failed, so this may be out of date.'}</p>
      </div>
      <input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="Find a stock, such as NVDA" aria-label="Find a stock" />
    </header>

    <section className="nn-card">
      <h2>Which stock could be next?</h2>
      <p className="nn-help">These liquid stocks beat SPY by at least 10% in three days. The strategy sells one short only when all five rules pass.
        {watch?.target_session && ` This is a preview for ${longDate(watch.target_session)}; the final check runs at 9:26 ET that morning.`}</p>
      {watch?.candidates == null
        ? <p role="status">{watch && (watch.history_sessions ?? 0) < (watch.history_needed ?? 60)
          ? `The system is reading past news after a restart: ${watch.history_sessions ?? 0} of ${watch.history_needed ?? 60} sessions done. Candidates appear when it finishes.`
          : 'Checking the rules…'}</p>
        : candidates.length === 0 ? <p>{wanted ? `${wanted} is not a candidate now.` : 'No stock has risen enough to be a candidate.'}</p>
          : <div className="nn-scroll"><table>
            <thead><tr><th>Stock</th><th>3-day gain vs SPY</th><th>Sentiment rank</th><th>Below 60-day high</th><th>News since the close</th><th>No recent earnings</th><th>Status</th></tr></thead>
            <tbody>{shown.map(item => {
              const missing = MISSING.filter(([key]) => !item[key]).map(([, text]) => text);
              return <Fragment key={item.symbol}>
                <tr className={missing.length ? '' : 'ready'}>
                  <td><strong>{item.symbol}</strong><small>${item.close.toFixed(2)}</small></td>
                  <td><Mark ok>{signed(item.gain3_pct, 1)}</Mark></td>
                  <td><Mark ok={item.sentiment_ok}>{item.sentiment_rank} of 100</Mark></td>
                  <td><Mark ok={item.room_ok}>{item.below_high_pct === null ? 'No data' : `${item.below_high_pct.toFixed(1)}%`}</Mark></td>
                  <td><Mark ok={item.news_ok}>{item.news_ok ? 'Yes' : 'Not yet'}</Mark></td>
                  <td><Mark ok={item.earnings_ok}>{item.earnings_ok ? 'Yes' : 'Recent release'}</Mark></td>
                  <td><b className={missing.length ? 'wait' : 'go'}>{missing.length ? `${item.passed} of 5` : 'All rules pass'}</b>{missing.length > 0 && <small>Needs {missing.join(' and ')}</small>}</td>
                </tr>
                {item.headlines.length > 0 && <tr className="nn-why"><td colSpan={7}>{item.headlines.map(text => <p key={text}>{text}</p>)}</td></tr>}
              </Fragment>;
            })}</tbody>
          </table></div>}
      {!wanted && candidates.length > 10 && <button className="nn-more" onClick={() => setAll(!all)}>{all ? 'Show fewer' : `Show all ${candidates.length}`}</button>}
      {watch?.close_date && <p className="nn-help">Prices are from the close on {longDate(watch.close_date)}. Paper trading research, not investment advice.</p>}
    </section>

    <section className="nn-card">
      <h2>Earnings just released</h2>
      <p className="nn-help">Filings from the SEC. The bar shows how the stock moved, compared with SPY, on the day the market reacted. The strategy waits five sessions after a release.</p>
      {watch?.earnings == null ? <p role="status">Reading the latest filings…</p>
        : earnings.length === 0 ? <p>{wanted ? `No recent release from ${wanted}.` : 'No followed company has released earnings since the previous close.'}</p>
          : <ul className="nn-earn">{earnings.map(item => <li key={item.symbol}>
            <strong>{item.symbol}</strong><time dateTime={item.time}>{stamp(item.time)}</time>
            <span className="nn-bar">{item.move_pct !== null && <i className={item.move_pct >= 0 ? 'rise' : 'fall'} style={{ width: `${Math.abs(item.move_pct) / widest * 50}%` }} />}</span>
            <b className={item.move_pct === null ? '' : item.move_pct >= 0 ? 'up' : 'down'}>{item.move_pct === null ? item.session ? `Reacts ${stamp(`${item.session}T17:00:00Z`).split(',')[0]}` : 'Pending' : signed(item.move_pct, 1)}</b>
          </li>)}</ul>}
    </section>

    <section className="nn-card">
      <h2>Latest company news</h2>
      <p className="nn-help">The last column is our model’s reading: the opening move, compared with SPY, that similar news led to in the past.</p>
      {news.length ? <ul className="nn-news">{news.map((item, i) => <li key={`${item.time}-${i}`}>
        <time dateTime={item.time}>{stamp(item.time)}</time>
        <strong>{item.symbols.join(', ')}</strong>
        <p>{item.headline}<small>{item.source}</small></p>
        <b className={item.score_pct === null ? '' : item.score_pct >= 0.05 ? 'up' : item.score_pct <= -0.05 ? 'down' : ''}>{item.score_pct === null ? 'Scoring…' : signed(item.score_pct, 2)}</b>
      </li>)}</ul> : <p role="status">{wanted ? `No recent news about ${wanted}.` : watch?.state === 'ready' ? 'No company news since the last close.' : 'Loading…'}</p>}
    </section>
  </div>;
}
