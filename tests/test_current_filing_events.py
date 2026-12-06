import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from current_filing_events import SOURCE_URL, aware, discovery_events, filing_rows, refresh_current_filings

CIK = 1045810
SRC = SOURCE_URL.format(CIK)
BASE = '2026-12-01T15:00:00+00:00'
READ = '2026-12-01T15:05:00+00:00'
INITIAL = '2026-12-01T15:10:00+00:00'
NEXT = '2026-12-01T15:35:00+00:00'


def line(index, form='8-K', items='1.01,2.03,9.01', published=BASE):
    return [form, published, f'0001045810-26-{index:06d}', f'doc{index}.htm', items, '2026-12-01']


def submission(*rows, symbol='NVDA'):
    cols=('form', 'acceptanceDateTime', 'accessionNumber', 'primaryDocument', 'items', 'reportDate')
    return {'cik':CIK, 'tickers':[symbol], 'name':'NVIDIA', 'filings':{'recent':dict(zip(cols, zip(*rows)))}}


def poll(path, rows, receipt, symbol='NVDA'):
    path.mkdir(exist_ok=True)
    raw = json.dumps(submission(*rows, symbol=symbol)).encode()
    sha = hashlib.sha256(raw).hexdigest()
    with sqlite3.connect(path/'archive.sqlite3') as db:
        db.execute('CREATE TABLE IF NOT EXISTS bodies(sha PRIMARY KEY, compressed)')
        db.execute('CREATE TABLE IF NOT EXISTS polls(url, received, status, sha)')
        db.execute('INSERT OR IGNORE INTO bodies VALUES (?,?)', (sha,zlib.compress(raw)))
        db.execute('INSERT INTO polls VALUES (?,?,?,?)', (SRC,receipt,200,sha))


def refresh(base, at):
    return refresh_current_filings(base/'src',base/'state',symbols=['NVDA'],clock=lambda:at)


def test_items_are_distinct_from_direction_and_6k_requires_review():
    report=submission(line(1),line(2,form='6-K',items=''),line(3,items='7.01,8.01'))
    msa, foreign, other = list(filing_rows(report,'NVDA',CIK,READ))
    assert msa['event_types']==['material_definitive_agreement','financial_obligation','financial_statements_or_exhibits']
    assert foreign['event_types']==['foreign_issuer_current_report']
    assert other['event_types']==['regulation_fd_disclosure','other_material_event']
    assert all(r['direction']==0 for r in (msa,foreign,other))
    assert list(filing_rows(report,'NVDA',CIK,'2026-12-01T14:00:00Z'))==[]


def test_receipts_and_forward_admission(tmp_path):
    poll(tmp_path/'src',[line(1)],READ)
    r=refresh(tmp_path,INITIAL)
    e=r['events'][0]
    assert e['first_received_at_utc']==READ and e['available_at_utc']==INITIAL
    assert not discovery_events(r,aware(BASE),aware(READ))
    assert not discovery_events(r,aware(BASE),aware(INITIAL),forward_only=True)
    second='2026-12-01T15:20:00+00:00'
    poll(tmp_path/'src',[line(1),line(2,items='2.02',published='2026-12-01T15:15:00Z'),
                          line(3,form='8-K/A',items='2.02')],second)
    r=refresh(tmp_path,NEXT)
    es=discovery_events(r,aware(BASE),aware(NEXT),forward_only=True)
    assert len(es)==1 and es[0]['filing_items']==['2.02'] and es[0]['event_type']=='earnings_or_financial_condition'
    assert es[0]['received']==second and es[0]['classified_at']==NEXT
    assert refresh(tmp_path,'2026-12-01T15:40:00Z')['events']==r['events']


def test_metadata_revision_returning_to_old_content_cannot_reuse_earlier_classification(tmp_path):
    source=tmp_path/'src'
    poll(source,[line(1,items='7.01')],READ)
    initial=refresh(tmp_path,INITIAL)['events'][0]
    poll(source,[line(1,items='7.01,8.01')],'2026-12-01T15:12:00Z')
    changed=refresh(tmp_path,'2026-12-01T15:13:00Z')['events'][0]
    assert changed['version']!=initial['version'] and changed['observation_kind']=='metadata_revision'
    poll(source,[line(1,items='7.01')],'2026-12-01T15:15:00Z')
    back=refresh(tmp_path,'2026-12-01T15:16:00Z')['events'][0]
    assert back['version']==initial['version'] and back['available_at_utc']=='2026-12-01T15:16:00Z'
    assert back['observation_kind']=='metadata_revision'


def test_wrong_issuer_and_missing_cache_are_visible(tmp_path):
    assert refresh(tmp_path,INITIAL)['status']=='missing_source'
    poll(tmp_path/'src',[line(1)],READ,symbol='XYZ')
    result=refresh(tmp_path,INITIAL)
    assert result['coverage']['NVDA']['status']=='invalid_source'
    assert result['events']==[]
