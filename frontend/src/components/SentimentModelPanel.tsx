import { useEffect, useState } from 'react';
import { API_BASE } from '../config';

interface Summary {
  from: string;
  to: string;
  mornings: number;
  scored: number;
  ic: number;
  ic_t: number;
  ic_positive_days: number;
  gap_by_quintile: number[];
  gap_spread: number;
  gap_spread_t: number;
  after_by_quintile: number[];
  after_spread: number;
  after_spread_t: number;
  ablation: { label: string; signals: number; win: number; avg: number; avg_untuned: number }[];
}

const GROUPS = ['Lowest', '2', '3', '4', 'Highest'];
const signed = (value: number, digits: number) => `${value > 0 ? '+' : ''}${value.toFixed(digits)}`;
const longDate = (value: string) => new Date(`${value}T12:00:00Z`).toLocaleDateString('en-US', { month: 'long', day: 'numeric', timeZone: 'UTC' });

function QuintileChart({ values, label }: { values: number[]; label: string }) {
  const pad = 22;
  const top = Math.max(0, ...values);
  const span = top - Math.min(0, ...values) || 1;
  const height = 210 - 2 * pad;
  const y = (value: number) => pad + ((top - value) / span) * height;
  return <figure style={{ margin: 0 }} aria-label={`${label}: ${values.map((value, i) => `${GROUPS[i]} ${signed(value, 2)}%`).join(', ')}`}>
    <div className="sm-chart">{values.map((value, i) => <div className="sm-col" key={GROUPS[i]} title={`Sentiment group ${GROUPS[i]}: ${signed(value, 2)}%`}>
      <div className="sm-zero" style={{ top: y(0) }} />
      <div className="sm-bar" style={{ top: Math.min(y(0), y(value)), height: Math.max(1, Math.abs(y(value) - y(0))), borderRadius: value >= 0 ? '4px 4px 0 0' : '0 0 4px 4px' }} />
      <div className="sm-val" style={{ top: value >= 0 ? y(value) - 20 : y(value) + 3 }}>{signed(value, 2)}%</div>
    </div>)}</div>
    <div className="sm-axis" aria-hidden="true">{GROUPS.map(group => <span key={group}>{group}</span>)}</div>
  </figure>;
}

export function SentimentModelPanel() {
  const [data, setData] = useState<Summary | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    fetch(`${API_BASE}/charts/financial_sentiment_summary.json`, { signal: controller.signal })
      .then(response => { if (!response.ok) throw new Error(String(response.status)); return response.json() as Promise<Summary>; })
      .then(setData)
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, []);

  if (failed) return <div className="fsr-message fsr-error" role="alert"><strong>Model results unavailable</strong><p>Reload the page to try again.</p></div>;
  if (!data) return <div className="fsr-message" role="status">Loading model results…</div>;

  return <div className="sm-panel">
    <div className="sm-kpis">
      <div><span>News scores tested</span><strong>{data.scored.toLocaleString('en-US')}</strong><small>One per stock and morning, {longDate(data.from)} to {longDate(data.to)}, 2026</small></div>
      <div><span>Rank correlation with the opening move</span><strong>{signed(data.ic, 3)}</strong><small>Daily average, t = {data.ic_t}</small></div>
      <div><span>Mornings with a positive correlation</span><strong>{data.ic_positive_days}%</strong><small>Of {data.mornings} trading days</small></div>
      <div><span>Opening move, highest minus lowest group</span><strong>{signed(data.gap_spread, 2)}%</strong><small>Relative to SPY, t = {data.gap_spread_t}</small></div>
    </div>

    <div className="sm-two">
      <section className="fsr-card" aria-labelledby="sm-gap">
        <h2 id="sm-gap">Good news lifts the open</h2>
        <p className="fsr-help">Average opening move relative to SPY. Stocks are sorted each morning into five groups by that day’s news score.</p>
        <QuintileChart values={data.gap_by_quintile} label="Opening move relative to SPY by news score group" />
      </section>
      <section className="fsr-card" aria-labelledby="sm-after">
        <h2 id="sm-after">Sustained excitement then fades</h2>
        <p className="fsr-help">Average five-session return after the open, relative to SPY. Large, liquid stocks, sorted by two weeks of accumulated sentiment. Highest minus lowest: {signed(data.after_spread, 2)}%, t = {data.after_spread_t}.</p>
        <QuintileChart values={data.after_by_quintile} label="Five-session return after the open relative to SPY by accumulated sentiment group" />
      </section>
    </div>

    <section className="fsr-card" aria-labelledby="sm-how">
      <h2 id="sm-how">How the model works</h2>
      <ol className="sm-steps">
        <li><h3>1. Collect</h3><p>Company news from the previous close to 09:25 ET.</p></li>
        <li><h3>2. Read</h3><p>A language model (MiniLM) turns each stock’s news into a numeric representation.</p></li>
        <li><h3>3. Score</h3><p>A ridge regression predicts the opening move relative to SPY. For these tests it was refit every morning on earlier news only.</p></li>
        <li><h3>4. Accumulate</h3><p>Scores build up over about two weeks. A high total marks a stock the news has been talking up.</p></li>
      </ol>
    </section>

    <section className="fsr-card" aria-labelledby="sm-use">
      <h2 id="sm-use">What it adds to the strategy</h2>
      <p className="fsr-help">The News Reversal Strategy shorts stocks after a fast run-up. The sentiment filter keeps 153 of 881 candidates and raises both the win rate and the average return.</p>
      <div className="sm-scroll"><table className="sm-table"><thead><tr><th scope="col">Version</th><th scope="col">Signals</th><th scope="col">Win rate</th><th scope="col">Average per signal</th><th scope="col">Average, months not used for tuning</th></tr></thead>
        <tbody>{data.ablation.map(row => <tr key={row.label}><th scope="row">{row.label}</th><td>{row.signals}</td><td>{row.win}%</td><td>{signed(row.avg, 1)}%</td><td>{signed(row.avg_untuned, 1)}%</td></tr>)}</tbody></table></div>
      <p className="fsr-help">Simulated short trades after 0.10% round-trip cost. The price conditions do most of the work; in the months not used for tuning (June and October to December), sentiment adds a smaller gain.</p>
    </section>
  </div>;
}
