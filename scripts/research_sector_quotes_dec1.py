"""Supplement the frozen LDOS window with strictly pre-boundary regular SIP quotes."""
from datetime import timedelta
from decimal import Decimal
import json
import math
import re
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from research_sector_windows_dec1 import DEFAULT, ROOT, Sources, credential_pair, stamp, utc, atomic_report
from discover_issuer_events import BASE

SYMBOLS = ('LDOS','SPY','ITA')
BOUNDARIES = ('2026-12-01T15:22:00Z','2026-12-01T15:27:00Z')


def nearest(client, symbol, boundary, codes):
    at = utc(boundary)
    origin = at-timedelta(minutes=1)
    params = dict(start=origin.isoformat(),end=(at-timedelta(seconds=1)).strftime('%Y-%m-%dT%H:%M:%S')+'.999999999Z',
                  feed='sip',sort='desc',limit=100)
    token = None
    seen = set()
    top = None
    values = set()
    while True:
        if token:
            params['page_token'] = token
        url = f'{BASE}/v2/stocks/{symbol}/quotes'
        payload = json.loads(client.get('sip_quote_sensitivity',url,params)[0])
        if payload.get('symbol') != symbol:
            raise ValueError('Unexpected symbol')
        quotes = payload['quotes']
        for q in quotes:
            t = q['t']
            if not origin <= utc(t) < at:
                continue
            if (q.get('z') not in codes or q.get('c') != ['R'] or
                    not all(isinstance(q.get(k),(float,int)) and math.isfinite(q[k]) and q[k]>0 for k in ('bp','ap','bs','as'))
                    or not q['bp'] < q['ap']):
                continue
            if top and t != top:
                break
            top = t
            values.add((Decimal(str(q['bp'])),Decimal(str(q['ap']))))
        token=payload.get('next_page_token')
        if not token or (top and quotes[-1]['t'] != top):
            break
        if token in seen:
            raise ValueError('Repeated quote cursor')
        seen.add(token)
    if not top or len(values) != 1:
        return dict(state='no_unambiguous_valid_quote',boundary_utc=boundary)
    bid,ask = next(iter(values))
    mid = (bid+ask)/2
    suffix = re.search(r':\d{2}(?:\.(\d+))?Z$',top)
    if not suffix:
        raise ValueError('Expected a UTC SIP quote timestamp')
    seconds = Decimal(int((at-utc(top).replace(microsecond=0)).total_seconds())) - Decimal('0.'+(suffix[1] or '0'))
    return dict(state='available',boundary_utc=boundary,quote_time_utc=top,
                seconds_before_boundary=float(seconds),
                mid_usd=float(mid),spread_usd=float(ask-bid),spread_bps=round(float((ask-bid)/mid*10_000),4))


def main():
    client = Sources(*credential_pair(),DEFAULT)
    codes={}
    for tape in ('A','B'):
        code=json.loads(client.get('sip_quote_condition_codes',BASE+'/v2/stocks/meta/conditions/quote',{'tape':tape})[0])
        if code.get('R') != 'Regular Market Maker Open':
            raise ValueError('Unrecognized regular quote condition')
        codes[tape]=code['R']
    results={}
    for symbol in SYMBOLS:
        quotes = [nearest(client,symbol,t,codes) for t in BOUNDARIES]
        move = None
        if all(q['state']=='available' for q in quotes):
            move=round((quotes[-1]['mid_usd']/quotes[0]['mid_usd']-1)*10000,4)
        results[symbol] = dict(boundary_quotes=quotes,mid_change_bps=move)
    payload=dict(observed_at_utc=stamp().isoformat(),symbols=results,condition_code=codes,
                 interpretation='Sensitivity for the original incomplete LDOS trade-bar window. Last regular, positive-size, unlocked two-sided SIP quote strictly before each boundary, with a 60-second search limit. Midpoints are indications, not transactions.',
                 lookback_seconds=60,quote_feed='sip',
                 sources=[{k:r[k] for k in ('source','received_at','sha256')} for r in client.logs],
                 reference='https://docs.alpaca.markets/reference/stockquotesingle-1')
    atomic_report(DEFAULT/'quotes_full.json',payload)
    public_rows = {
        symbol: dict(mid_change_bps=row['mid_change_bps'], boundary_quotes=[
            {k:v for k,v in q.items() if k not in ('mid_usd','spread_usd')}
            for q in row['boundary_quotes']])
        for symbol,row in results.items()
    }
    atomic_report(ROOT/'reports/strategy_flex_20261201/sector_quotes.json',dict(payload,symbols=public_rows))
    print(json.dumps(public_rows,indent=2))


if __name__=='__main__':
    main()
