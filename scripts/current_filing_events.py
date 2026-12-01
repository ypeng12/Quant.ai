"""Index SEC 8-K and 6-K metadata using the issuer collector's real response receipts."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import zlib

from collect_issuer_evidence import CIKS, atomic_report, aware, now, packed

SUPPORT = Path.home() / "Library/Application Support/QuantAI/market-discovery"
SOURCE = SUPPORT / "sources"
STATE = SUPPORT / "archive/current-filings"
SOURCE_URL = "https://data.sec.gov/submissions/CIK{:010d}.json"
FORMS = {"8-K", "8-K/A", "6-K", "6-K/A"}
ITEMS = {
    "1.01": "material_definitive_agreement",
    "1.02": "material_agreement_termination",
    "1.03": "bankruptcy_or_receivership",
    "1.05": "material_cybersecurity_incident",
    "2.01": "asset_acquisition_or_disposition_completed",
    "2.02": "earnings_or_financial_condition",
    "2.03": "financial_obligation",
    "2.05": "exit_or_disposal_costs",
    "2.06": "material_impairment",
    "3.01": "listing_compliance",
    "3.02": "unregistered_equity_sale",
    "3.03": "security_holder_rights_change",
    "4.01": "accountant_change",
    "4.02": "financial_statement_nonreliance",
    "5.01": "control_change",
    "5.02": "leadership_or_compensation",
    "5.03": "governance_or_fiscal_year_change",
    "5.07": "shareholder_vote",
    "7.01": "regulation_fd_disclosure",
    "8.01": "other_material_event",
    "9.01": "financial_statements_or_exhibits",
}
POLICY = "sec_current_report_item_metadata_v1"


def filing_rows(submission, symbol, cik, receipt):
    if int(submission['cik']) != cik or symbol not in submission['tickers']:
        raise ValueError("SEC issuer identity mismatch")
    columns = submission['filings']['recent']
    fields = ('form', 'acceptanceDateTime', 'accessionNumber', 'primaryDocument', 'items', 'reportDate')
    if len({len(columns[key]) for key in fields}) != 1:
        raise ValueError("Misaligned SEC columns")
    for form, accepted, accession, doc, items, report_date in zip(*(columns[key] for key in fields)):
        if form not in FORMS:
            continue
        accepted = aware(accepted)
        if accepted > aware(receipt):
            continue
        if (not re.fullmatch(r'\d{10}-\d{2}-\d{6}', accession)
                or not re.fullmatch(r'[\w.-]+', doc) or doc in ('.', '..')):
            raise ValueError('Invalid SEC document identifier')
        codes = sorted({item.strip() for item in items.split(',') if item.strip()})
        if not all(re.fullmatch(r'\d\.\d{2}', item) for item in codes):
            raise ValueError('Unrecognized SEC item format')
        is_8k = form.startswith('8-K')
        if is_8k:
            types = [ITEMS.get(code, 'unmapped_item_' + code) for code in codes] or ['unclassified_current_report']
        else:
            types = ['foreign_issuer_current_report']
        yield {
            'symbol': symbol, 'issuer': submission['name'], 'cik': f'{cik:010d}',
            'form': form, 'is_amendment': form.endswith('/A'), 'accession': accession,
            'published_at_utc': accepted.isoformat(), 'report_date': report_date or None,
            'url': f'https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace("-", "")}/{doc}',
            'item_codes': codes, 'event_types': types, 'event_type': types[0],
            'headline': f"{symbol} SEC {form}: " + ", ".join(label.replace('_', ' ') for label in types),
            'direction': 0, 'evidence_level': 'structured_submission_metadata',
        }


def prepare(state):
    state.executescript("""
        CREATE TABLE IF NOT EXISTS receipts(
            symbol TEXT, received TEXT, sha TEXT, PRIMARY KEY(symbol,received,sha)
        );
        CREATE TABLE IF NOT EXISTS versions(
            symbol TEXT, accession TEXT, version TEXT, payload TEXT,
            PRIMARY KEY(symbol,accession,version)
        );
        CREATE TABLE IF NOT EXISTS transitions(
            symbol TEXT, accession TEXT, version TEXT, received TEXT, payload TEXT,
            PRIMARY KEY(symbol,accession,version,received)
        );
        CREATE TABLE IF NOT EXISTS heads(
            symbol TEXT, accession TEXT, version TEXT, receipt TEXT,
            PRIMARY KEY(symbol,accession)
        );
    """)


def ingest(source, state, symbol, cik, receipts, clock):
    baseline = state.execute('SELECT 1 FROM receipts WHERE symbol=? LIMIT 1', (symbol,)).fetchone() is None
    for received, status, sha in receipts:
        if status != 200 or state.execute(
            'SELECT 1 FROM receipts WHERE symbol=? AND received=? AND sha=?', (symbol, received, sha)
        ).fetchone():
            continue
        # Repeated, identical polls can reuse a validated body until the source changes again.
        previous = state.execute(
            'SELECT sha FROM receipts WHERE symbol=? ORDER BY received DESC LIMIT 1', (symbol,)
        ).fetchone()
        if not previous or previous[0] != sha:
            response = source.execute('SELECT compressed FROM bodies WHERE sha=?', (sha,)).fetchone()
            if response is None:
                raise ValueError("Missing SEC source body")
            raw = zlib.decompress(response[0])
            if sha256(raw).hexdigest() != sha:
                raise ValueError("SEC source checksum mismatch")
            filings = list(filing_rows(json.loads(raw),symbol,cik,received))
            for filing in filings:
                accession = filing['accession']
                version = sha256(packed([POLICY, filing]).encode()).hexdigest()
                head = state.execute('SELECT version,receipt FROM heads WHERE symbol=? AND accession=?',
                                     (symbol,accession)).fetchone()
                if head and head[0] == version:
                    continue
                ready = clock()
                if aware(ready) < aware(received):
                    raise ValueError("Classification precedes SEC receipt")
                kind = 'initial_inventory' if baseline else 'metadata_revision' if head else 'newly_observed'
                evidence = {**filing, 'version':version, 'observation_kind':kind,
                            'first_received_at_utc':received, 'available_at_utc':ready,
                            'source_sha256':sha, 'submissions_url': SOURCE_URL.format(cik)}
                state.execute('INSERT OR IGNORE INTO versions VALUES (?,?,?,?)',
                              (symbol,accession,version,packed(evidence)))
                state.execute('INSERT OR IGNORE INTO transitions VALUES (?,?,?,?,?)',
                              (symbol,accession,version,received,packed(evidence)))
                if not head or aware(received) >= aware(head[1]):
                    state.execute('INSERT OR REPLACE INTO heads VALUES (?,?,?,?)',
                                  (symbol,accession,version,received))
        state.execute('INSERT INTO receipts VALUES (?,?,?)', (symbol,received,sha))


def refresh_current_filings(source_archive, state_archive, *, lookback_days=45, symbols=CIKS, clock=now):
    """Index archived submissions; rows are usable only at their recorded classification clock."""
    if lookback_days < 1:
        raise ValueError('Positive lookback required')
    coverage = {}
    path = Path(source_archive) / 'archive.sqlite3'
    start = aware(clock())
    if not path.is_file():
        return {'captured_at_utc':start.isoformat(), 'coverage':{}, 'status':'missing_source',
                'lookback_days':lookback_days, 'events':[]}
    state_archive = Path(state_archive)
    state_archive.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)) as source, closing(
        sqlite3.connect(state_archive / (POLICY + '.sqlite3'), timeout=20)
    ) as state:
        prepare(state)
        state.execute('BEGIN IMMEDIATE')
        for symbol in symbols:
            cik = CIKS[symbol]
            rows = source.execute('SELECT received,status,sha FROM polls WHERE url=? ORDER BY received',
                                  (SOURCE_URL.format(cik),)).fetchall()
            rows = [row for row in rows if aware(row[0]) <= start]
            case = {'status':'no_success', 'last_poll_utc':rows[-1][0] if rows else None,
                    'last_http_status':rows[-1][1] if rows else None}
            coverage[symbol] = case
            if not any(r[1] == 200 for r in rows):
                continue
            state.execute('SAVEPOINT issuer')
            try:
                ingest(source,state,symbol,cik,rows,clock)
                case['last_verified_poll_utc'] = max(r[0] for r in rows if r[1] == 200)
                case['status'] = 'available' if rows[-1][1] == 200 else 'last_request_failed'
            except (ValueError, KeyError, TypeError, zlib.error) as exc:
                state.execute('ROLLBACK TO issuer')
                case.update(status='invalid_source', error=str(exc))
            finally:
                state.execute('RELEASE issuer')
        state.commit()
        earliest = start-timedelta(days=lookback_days)
        current = state.execute('''SELECT COALESCE(t.payload,v.payload) FROM heads h
            JOIN versions v USING(symbol,accession,version)
            LEFT JOIN transitions t ON h.symbol=t.symbol AND h.accession=t.accession AND h.version=t.version
            AND h.receipt=t.received''')
        rows = [json.loads(s) for (s,) in current]
        events = [r for r in rows if r['symbol'] in coverage and earliest <= aware(r['published_at_utc']) <= start]
    events.sort(key=lambda r:(r['published_at_utc'], r['symbol'], r['accession']), reverse=True)
    return {'captured_at_utc':clock(), 'coverage':coverage, 'lookback_days':lookback_days,
            'status':'available' if all(c['status']=='available' for c in coverage.values()) else 'partial',
            'policy':POLICY, 'events':events}


def discovery_events(report, since, cutoff, *, forward_only=False):
    output = []
    for r in report['events']:
        if not (since <= aware(r['published_at_utc']) <= cutoff and aware(r['available_at_utc']) <= cutoff):
            continue
        kind = r['observation_kind']
        fresh = (kind == 'newly_observed' and not r['is_amendment'] and
                 report['coverage'].get(r['symbol'],{}).get('status') == 'available')
        if forward_only and not fresh:
            continue
        output.append(dict(symbol=r['symbol'], id='sec:'+r['accession'], source='sec_current_filing',
                           headline=r['headline'], url=r['url'], version=r['available_at_utc'],
                           received=r['first_received_at_utc'], published=r['published_at_utc'],
                           event_type=r['event_type'], event_types=r['event_types'], direction=0,
                           filing_items=r['item_codes'], form=r['form'], accession=r['accession'],
                           observation_kind=kind, forward_eligible=fresh, classified_at=r['available_at_utc'],
                           source_sha256=r['source_sha256']))
    return output


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source-archive', type=Path, default=SOURCE)
    p.add_argument('--state-archive', type=Path, default=STATE)
    p.add_argument('--lookback-days', type=int, default=45)
    p.add_argument('--output', type=Path)
    args = p.parse_args()
    report = refresh_current_filings(args.source_archive,args.state_archive,lookback_days=args.lookback_days)
    report['form_counts'] = dict(Counter(e['form'] for e in report['events']))
    report['category_counts'] = dict(Counter(k for e in report['events'] for k in e['event_types']))
    if args.output:
        atomic_report(args.output, report)
    print(packed({'status':report['status'], 'captured_at_utc':report['captured_at_utc'],
                  'eligible_issuer_receipts':sum(c['status']=='available' for c in report['coverage'].values()),
                  'filings':len(report['events']), 'form_counts':report['form_counts'],
                  'category_counts':report['category_counts']}))


if __name__ == '__main__':
    main()
