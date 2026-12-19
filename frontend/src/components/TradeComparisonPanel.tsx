import { useState } from 'react';
import { PriceActionReplayChart } from './PriceActionReplayChart';
import { StrategyTradeReplay } from './StrategyTradeReplay';
import './TradeReplay.css';

interface TradeComparisonPanelProps {
  watchlist: string[];
  activeTicker: string;
  onSelectTicker: (ticker: string) => void;
}

const VIEWS = [
  { id: 'strategy', label: 'Strategy trades', help: 'Every simulated trade of the News Reversal Strategy on daily candles.' },
  { id: 'broker', label: 'Paper account fills', help: 'Confirmed fills of the Paper account on 5-minute prices. Fills before December 21, 2026 come from an earlier strategy.' },
] as const;

export function TradeComparisonPanel({ watchlist, activeTicker, onSelectTicker }: TradeComparisonPanelProps) {
  const [view, setView] = useState<(typeof VIEWS)[number]['id']>('strategy');
  return <div className="trade-replay">
    <header>
      <h1>Trade Replay</h1>
      <div className="trade-replay-views">{VIEWS.map(item =>
        <button key={item.id} aria-pressed={view === item.id} onClick={() => setView(item.id)}>{item.label}</button>)}</div>
      <p>{VIEWS.find(item => item.id === view)?.help}</p>
    </header>
    {view === 'strategy' ? <StrategyTradeReplay />
      : <PriceActionReplayChart source="broker" ticker={activeTicker || 'TSLA'} watchlist={watchlist} onSelectTicker={onSelectTicker} refreshKey={0} />}
  </div>;
}
