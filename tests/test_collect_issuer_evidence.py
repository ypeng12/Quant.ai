from datetime import datetime, timezone
import json
import sqlite3
import zlib

import pytest

from scripts import collect_issuer_evidence as sources


ACC = '0000002488-26-000191'
PRIOR = '0000002488-25-000191'
END = '2026-09-26'
STAMP = '2026-11-04T13:00:00+00:00'


def filing(acc=ACC):
    return dict(accession=acc, form='10-Q', report_end=END)


def fact(start, end, value, acc=ACC):
    return dict(start=start, end=end, val=value, form='10-Q', accn=acc)


def test_only_same_filing_quarter_and_same_unit_are_compared():
    rows = [fact('2026-06-28', END, 240), fact('2025-06-29', '2025-09-27', 200),
            fact('2026-01-01', END, 850), fact('2025-01-01', '2025-09-27', 650),
            fact('2025-06-29', '2025-09-27', 180, PRIOR)]
    tx = {'Revenues': {'units': {'USD': rows}},
          'RevenueFromContractWithCustomerExcludingAssessedTax': {'units': {'USD': [fact('2026-06-28', END, 7)]}}}
    metric = sources.metric_from_filing(tx, sources.GAAP['revenue'], 'revenue', filing(), 'us-gaap')
    assert (metric['value'], metric['prior_year_value'], metric['yoy_pct'], metric['tag']) == (240, 200, 20, 'Revenues')
    rows.append(fact('2025-06-29', '2025-09-27', 210))
    assert sources.metric_from_filing(tx, ('Revenues',), 'revenue', filing(), 'us-gaap')['yoy_pct'] is None
    rows[1] = rows.pop()
    rows[1]['val'] = -100
    m = sources.metric_from_filing(tx, ('Revenues',), 'revenue', filing(), 'us-gaap')
    assert m['yoy_change'] == 340 and m['yoy_pct'] is None
    tx['Revenues']['units']['TWD'] = rows
    assert sources.metric_from_filing(tx, ('Revenues',), 'revenue', filing(), 'us-gaap') is None


def test_quarter_choice_excludes_future_restatements_and_wrong_identity():
    recent = dict(form=['10-Q/A','10-Q','10-Q/A'], accessionNumber=['0000002488-26-000199',ACC,PRIOR],
                  reportDate=[END,END,'2025-09-27'], acceptanceDateTime=[
                      '2026-12-02T16:00:00Z', '2026-11-03T23:00:17Z', '2026-11-04T10:00:00Z'],
                  primaryDocument=['first.htm','base.htm','amend.htm'])
    sub = {'cik':'2488','name':'AMD','tickers':['AMD'],'filings':{'recent':recent}}
    selected = sources.select_filing(sub, 'AMD', 2488, STAMP)
    assert selected['accession'] == ACC
    assert sources.select_filing(sub, 'AMD', 2488, '2026-12-03T00:00:00+00:00')['form'] == '10-Q/A'
    with pytest.raises(ValueError, match='ticker/CIK'):
        sources.select_filing(sub, 'NVDA', 2488, STAMP)
    with pytest.raises(ValueError, match='CIK mismatch'):
        sources.filing_data('AMD', 2488, sub, {'cik': 1045810}, STAMP)


def test_seed_and_repeats_keep_first_receipt_and_snapshot_asof(tmp_path, monkeypatch):
    clock = iter(('2026-12-01T15:00:01+00:00','2026-12-01T16:00:01+00:00'))
    monkeypatch.setattr(sources, 'now', lambda: next(clock))
    with sqlite3.connect(tmp_path / 'archive.sqlite3') as db:
        sources.setup(db)
        original = sources.observe(db, 'sec:AMD', ACC, 'v1', '2026-12-01T15:00:00+00:00')
        sources.mark_initialized(db, 'sec:AMD')
        assert original['observation_kind'] == 'initial_inventory'
        assert sources.observe(db, 'sec:AMD', ACC, 'v1', '2026-12-02T15:00:00+00:00') == original
        edit = sources.observe(db, 'sec:AMD', ACC, 'v2', '2026-12-01T16:00:00+00:00')
        assert edit['observation_kind'] == 'revised' and edit['available_at_utc'] > original['available_at_utc']
        db.execute('INSERT INTO snapshots VALUES (?,?)', (original['available_at_utc'],zlib.compress(b'{"ok":true}')))
    assert sources.evidence_at(tmp_path, '2026-12-01T14:59:59Z') is None
    assert sources.evidence_at(tmp_path, datetime(2026,12,1,15,0,1,tzinfo=timezone.utc)) == {'ok':True}
    with pytest.raises(ValueError, match='timezone'):
        sources.evidence_at(tmp_path, '2026-12-01T15:00:01')


def test_new_body_changes_news_version_and_foreign_host_is_rejected():
    xml = ('<rss><channel><item><title>AMD Reports Third Quarter 2026 Financial Results</title>'
           '<link>https://ir.amd.com/news/one</link><description>Body</description>'
           '<pubDate>Tue, 03 Nov 26 16:15:00 -0500</pubDate></item></channel></rss>')
    src = sources.FEEDS['AMD']
    first, = sources.feed_items(xml.encode(), src, 'AMD')
    next_version, = sources.feed_items(xml.replace('Body','Updated').encode(), src, 'AMD')
    assert first['version'] != next_version['version'] and first['published_at_utc'] == '2026-11-03T21:15:00+00:00'
    assert first['consensus_surprise'] is None
    with pytest.raises(ValueError, match='URL'):
        list(sources.feed_items(xml.replace('://ir.amd.com','://other.test').encode(), src, 'AMD'))


def test_earnings_release_accepts_only_gaap_comparable_periods():
    rows = [['GAAP'], ['($ in billions, except earnings per share)','Q3 FY27','Q2 FY27','Q3 FY26','Q/Q*','Y/Y*']]
    rows += [[label,'$115.8','$96.2','$57.0','20 %','103 %']
             for label in ('Revenue', 'Operating income', 'Net income')]
    table = '<table>' + ''.join('<tr>' + ''.join(f'<td>{c}</td>' for c in r) + '</tr>' for r in rows) + '</table>'
    raw = ('<p>reported revenue for the third quarter ended October 25, 2026</p>'+table).encode()
    out = sources.nvidia_release(raw)
    assert out['report_end'] == '2026-10-25'
    assert out['metrics']['revenue']['yoy_pct'] == 103
    assert out['consensus_surprise'] is None
    for old, new in [(b'GAAP', b'Non-GAAP'), (b'Q3 FY26', b'Q2 FY26'), (b'in billions', b'in millions')]:
        with pytest.raises(ValueError):
            sources.nvidia_release(raw.replace(old,new))
