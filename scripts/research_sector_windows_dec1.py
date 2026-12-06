"""Audit fixed post-classification windows on consolidated stock, SPY and sector ETF bars."""
import argparse
from collections import defaultdict
from datetime import time
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from discover_issuer_events import MINUTE, NY, Sources, bars, first_window, stamp, utc
from scheduled_610_capture import credential_pair
from collect_issuer_evidence import atomic_report

DEFAULT = ROOT/'.local_backups/strategy-flex-20261201/sector'


def movement(tape, start):
    minutes = [start+i*MINUTE for i in range(5)]
    selected = {t: [] for t in minutes}
    for bar in tape:
        when = utc(bar['t'])
        if when in selected:
            selected[when].append(bar)
    complete = 0
    for rows in selected.values():
        if len(rows) != 1:
            continue
        b = rows[0]
        if (all(isinstance(b.get(k),(int,float)) and math.isfinite(b[k]) and b[k] > 0 for k in ('o','h','l','c','v'))
            and b['l'] <= min(b['o'],b['c']) <= max(b['o'],b['c']) <= b['h']):
            complete += 1
    if complete != 5:
        return None, complete
    return (selected[minutes[-1]][0]['c']/selected[minutes[0]][0]['o']-1)*10000, complete


def audit(events, archive):
    source = json.loads(events.read_text())
    if source['events'] and 'industry_proxy' in source['events'][0]:
        # A public diagnostic is sufficient to replay its original windows.
        source = dict(frozen_at=source['frozen_at'], source_snapshot_sha256=source['observer_snapshot_sha256'],
                      proxy_urls=source['references'], events=[
                          dict(symbol=r['symbol'], etf=r['industry_proxy'], identity=i,
                               first_classified=r['first_classified_utc'],
                               timely_for_intraday=r['all_events_timely_for_intraday'])
                          for r in source['events'] for i in r['event_identities']])
    groups = defaultdict(list)
    current = stamp()
    through = current.replace(second=0,microsecond=0)-16*MINUTE
    for e in source['events']:
        classified = utc(e['first_classified'])
        opening = classified.astimezone(NY).replace(hour=9,minute=30,second=0,microsecond=0)
        start = first_window(classified,opening)
        if start.astimezone(NY).date().isoformat() != '2026-12-01' or (start+5*MINUTE).astimezone(NY).time() > time(16):
            raise ValueError('Event outside diagnostic session')
        groups[start,e['symbol'],e['etf']].append(e)
    due = [(s,t,e) for s,t,e in groups if s+5*MINUTE <= through]
    results, tape, logs, error = [], {}, [], None
    if due:
        symbols = sorted({'SPY'} | {t for _,t,_ in due} | {e for _,_,e in due})
        client = Sources(*credential_pair(),archive)
        try:
            tape = bars(client,symbols,min(s for s,_,_ in due),max(s for s,_,_ in due)+4*MINUTE,'1Min','sip')
        except (OSError,ValueError,KeyError,RuntimeError) as exc:
            error = type(exc).__name__
        logs = [{k:r[k] for k in ('source','received_at','sha256')} for r in client.logs]
    for (start,symbol,etf),items in sorted(groups.items()):
        stop = start+5*MINUTE
        row = dict(symbol=symbol,industry_proxy=etf,event_count=len(items),first_classified_utc=items[0]['first_classified'],
                   event_identities=sorted(e['identity'] for e in items),all_events_timely_for_intraday=all(e['timely_for_intraday'] for e in items),
                   start_et=start.astimezone(NY).isoformat(),end_exclusive_et=stop.astimezone(NY).isoformat(),
                   due_at_et=(stop+16*MINUTE).astimezone(NY).isoformat())
        if stop > through:
            row['state'] = 'awaiting_delayed_bars'
        elif error:
            row.update(state='feed_unavailable',error=error)
        else:
            moves, counts = {}, {}
            for name in (symbol,'SPY',etf):
                moves[name],counts[name] = movement(tape.get(name,()),start)
            row['valid_minutes'] = counts
            row['return_bps'] = {k: round(v,3) if v is not None else None for k,v in moves.items()}
            row['state'] = 'complete' if all(v==5 for v in counts.values()) else 'incomplete'
            for name,left,right in [('stock_minus_spy_bps',symbol,'SPY'),('stock_minus_industry_bps',symbol,etf),
                                    ('industry_minus_spy_bps',etf,'SPY')]:
                row[name] = round(moves[left]-moves[right],3) if moves[left] is not None and moves[right] is not None else None
        results.append(row)
    return dict(observed_at_utc=stamp().isoformat(),delayed_data_through_utc=through.isoformat(),
                frozen_at=source['frozen_at'],observer_snapshot_sha256=source['source_snapshot_sha256'],
                method='First five complete clock minutes starting at or after issuer event classification. Raw consolidated SIP open to final close, in basis points. All five distinct valid trade bars are required per instrument.',
                interpretation='Industry proxies selected retrospectively by the business affected by the contract; no holdings claim. Windows overlap for multiple stocks and news items. Per-stock differences versus ETF and SPY describe co-movement; they do not identify a causal effect or a realizable trade.',
                references=source['proxy_urls'],market_data_sources=logs,events=results)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--events',type=Path,default=DEFAULT/'events.json')
    p.add_argument('--archive',type=Path,default=DEFAULT)
    p.add_argument('--output',type=Path,default=ROOT/'reports/strategy_flex_20261201/sector_windows.json')
    a=p.parse_args()
    r=audit(a.events,a.archive)
    atomic_report(a.output,r)
    print(json.dumps([(e['symbol'],e['state'],e.get('stock_minus_industry_bps')) for e in r['events']]))
