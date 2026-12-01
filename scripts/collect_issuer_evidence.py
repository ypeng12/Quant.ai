"""Capture verified SEC financials and issuer RSS evidence for the liquid equity panel.

Run with Python 3.11+. For historical decisions use evidence_at(archive, cutoff).
The initial source inventory is financial context. No broker API is used.
"""

import argparse
from contextlib import closing
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import fcntl
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener
from xml.etree import ElementTree
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app.research.opportunity_rotation import PANEL
from research.financial_sentiment_using_prices.company_facts import (
    API_DOCUMENTATION, METRICS, NoRedirect, digest, period_type, stamp,
)
from research.financial_sentiment_using_prices.opportunity_catalyst import classify_opportunity_catalyst

# Routing hints only. Each capture verifies the ticker and CIK in SEC submissions.
CIKS = dict(AAPL=320193, AMD=2488, AMZN=1018724, AVGO=1730168, BAC=70858,
            COIN=1679788, CRM=1108524, GOOGL=1652044, HOOD=1783879, INTC=50863,
            JPM=19617, MARA=1507605, META=1326801, MSFT=789019, MU=723125,
            NFLX=1065280, NVDA=1045810, ORCL=1341439, PLTR=1321655,
            SMCI=1375365, SNDK=2023554, TSLA=1318605, TSM=1046179, UBER=1543151)
FEEDS = {
    'NVDA': 'https://nvidianews.nvidia.com/cats/press_release.xml',
    'AMD': 'https://ir.amd.com/news-events/press-releases/rss',
}
IFRS = dict(revenue=('Revenue',), operating_income=('ProfitLossFromOperatingActivities',),
            net_income=('ProfitLoss',))
# Total revenues can include amounts outside contracts with customers (e.g. MARA).
# When the issuer files both facts, prefer its total rather than a component.
GAAP = {**METRICS, 'revenue': ('Revenues', 'SalesRevenueNet', 'RevenueFromContractWithCustomerExcludingAssessedTax')}
FIELDS = ('revenue', 'operating_income', 'net_income')
CLASSIFIER = digest(b''.join((ROOT / 'research/financial_sentiment_using_prices' / filename).read_bytes()
                             for filename in ('opportunity_catalyst.py', 'intraday_catalyst.py', 'event_extraction.py')))
FORMS = {'10-Q', '10-K', '20-F', '10-Q/A', '10-K/A', '20-F/A'}
DEFAULT_ARCHIVE = ROOT / '.local_backups/strategy-flex-20261201/sources'
MAX_BYTES = 48 * 1024 * 1024


def now():
    return stamp(datetime.now(timezone.utc))


def packed(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def aware(value):
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('Source timestamp has no timezone')
    return parsed.astimezone(timezone.utc)


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS bodies (sha TEXT PRIMARY KEY, compressed BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS polls (url TEXT, received TEXT, status INTEGER, sha TEXT);
        CREATE TABLE IF NOT EXISTS observations
          (source TEXT, entity TEXT, version TEXT, first_receipt TEXT, ready TEXT, kind TEXT,
           PRIMARY KEY(source, entity, version));
        CREATE TABLE IF NOT EXISTS classifications
          (version TEXT, pipeline TEXT, ready TEXT, PRIMARY KEY(version, pipeline));
        CREATE TABLE IF NOT EXISTS initialized (source TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS snapshots (completed TEXT PRIMARY KEY, report BLOB NOT NULL);
    """)


def fetch(db, url):
    # Identify the research project on every request. Operators may supply their own
    # SEC identity/contact in the environment; the header is never written to disk.
    headers = {'User-Agent': os.environ.get('SEC_USER_AGENT') or 'Quant.ai market research (read-only)',
               'X-Research-Contact': 'https://github.com/ypeng12/Quant.ai/issues'}
    try:
        response = build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=20)
    except HTTPError as exc:
        response = exc
    with response:
        raw = response.read(MAX_BYTES + 1)
        received, status = now(), response.getcode()
    if len(raw) > MAX_BYTES:
        raise ValueError('Source exceeded allowed capture size')
    sha = digest(raw)
    with db:
        db.execute('INSERT OR IGNORE INTO bodies VALUES (?,?)', (sha, zlib.compress(raw, 3)))
        db.execute('INSERT INTO polls VALUES (?,?,?,?)', (url, received, status, sha))
    if status != 200:
        raise ValueError(f'HTTP {status}')
    return raw, dict(url=url, received_at_utc=received, sha256=sha)


def select_filing(submissions, symbol, cik, cutoff):
    if int(submissions['cik']) != int(cik) or symbol not in submissions['tickers']:
        raise ValueError('SEC submissions ticker/CIK mismatch')
    columns = submissions['filings']['recent']
    candidates = []
    for i, form in enumerate(columns['form']):
        if form not in FORMS:
            continue
        accepted = stamp(aware(columns['acceptanceDateTime'][i]))
        end = columns['reportDate'][i]
        if not end or accepted > cutoff or end > accepted[:10]:
            continue
        accession, doc = columns['accessionNumber'][i], columns['primaryDocument'][i]
        if not re.fullmatch(r'\d{10}-\d{2}-\d{6}', accession) or not re.fullmatch(r'[\w.-]+', doc):
            raise ValueError('Unexpected SEC filing identifier')
        base = f'https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace("-", "")}'
        candidates.append(dict(form=form, accession=accession, report_end=end, accepted_at_utc=accepted,
                               url=base + '/' + doc))
    if not candidates:
        raise ValueError('No eligible periodic filing returned')
    return max(candidates, key=lambda f: (f['report_end'], f['accepted_at_utc']))


def metric_from_filing(taxonomy, tags, metric, filing, namespace):
    kind = 'quarter_length_duration' if filing['form'].startswith('10-Q') else 'annual_duration'
    end = date.fromisoformat(filing['report_end'])
    for tag in tags:
        selections = []
        for unit, rows in taxonomy.get(tag, {}).get('units', {}).items():
            if not re.fullmatch('[A-Z]{3}', unit):
                continue
            eligible = {}
            for index, row in enumerate(rows):
                if row.get('accn') != filing['accession'] or row.get('form') != filing['form']:
                    continue
                val = row.get('val')
                if type(val) not in (float, int) or not math.isfinite(val) or not row.get('start'):
                    continue
                row_kind, days = period_type(metric, row['start'], row['end'])
                if row_kind != kind:
                    continue
                key = row['end'], row['start'], val
                eligible[key] = dict(value=val, start=row['start'], end=row['end'], days=days, row_index=index)
            current = [r for r in eligible.values() if r['end'] == filing['report_end']]
            if len(current) != 1:
                continue
            curr = current[0]
            comparable = [r for r in eligible.values()
                          if 350 <= (end - date.fromisoformat(r['end'])).days <= 380
                          and abs(r['days'] - curr['days']) <= 8]
            prior = comparable[0] if len(comparable) == 1 else None
            before = prior['value'] if prior else None
            delta = curr['value'] - before if before is not None else None
            selections.append(dict(tag=tag, taxonomy=namespace, unit=unit, period_type=kind,
                                   value=curr['value'], start=curr['start'], end=curr['end'],
                                   source_row_index=curr['row_index'], prior_year_value=before,
                                   prior_start=prior['start'] if prior else None, prior_end=prior['end'] if prior else None,
                                   prior_source_row_index=prior['row_index'] if prior else None,
                                   yoy_change=delta, yoy_pct=round(100 * delta / before, 4) if prior and before > 0 else None))
        if len(selections) == 1:
            return selections[0]
        if selections:
            return None  # Multiple currencies with no verified reporting currency.
    return None


def filing_data(symbol, cik, sub, facts, cutoff):
    filing = select_filing(sub, symbol, cik, cutoff)
    if int(facts['cik']) != int(cik):
        raise ValueError('Company Facts CIK mismatch')
    ns = 'ifrs-full' if filing['form'].startswith('20-F') and 'ifrs-full' in facts['facts'] else 'us-gaap'
    tags = IFRS if ns == 'ifrs-full' else GAAP
    taxonomy = facts['facts'].get(ns, {})
    metrics = {field: value for field in FIELDS
               if (value := metric_from_filing(taxonomy, tags[field], field, filing, ns))}
    return dict(symbol=symbol, issuer=sub['name'], cik=f'{int(cik):010d}', filing=filing, metrics=metrics,
                missing_metrics=[field for field in FIELDS if field not in metrics],
                status='available' if metrics else 'no_matching_facts', consensus_surprise=None)


def observe(db, source, key, version, receipt):
    row = db.execute('SELECT first_receipt,ready,kind FROM observations WHERE source=? AND entity=? AND version=?',
                     (source, key, version)).fetchone()
    if row is None:
        established = db.execute('SELECT 1 FROM initialized WHERE source=?', (source,)).fetchone()
        has_key = db.execute('SELECT 1 FROM observations WHERE source=? AND entity=?', (source, key)).fetchone()
        kind = 'initial_inventory' if not established else ('revised' if has_key else 'newly_observed')
        row = (receipt, now(), kind)
        db.execute('INSERT INTO observations VALUES (?,?,?,?,?,?)', (source, key, version, *row))
    return dict(version=version, first_received_at_utc=row[0], available_at_utc=row[1], observation_kind=row[2])


def mark_initialized(db, source):
    db.execute('INSERT OR IGNORE INTO initialized VALUES (?)', (source,))


def company(db, symbol):
    cik = f'{CIKS[symbol]:010d}'
    source = 'sec:' + symbol
    sub, sr = fetch(db, 'https://data.sec.gov/submissions/CIK' + cik + '.json')
    submissions = json.loads(sub)
    select_filing(submissions, symbol, cik, sr['received_at_utc'])
    time.sleep(.22)
    raw, fr = fetch(db, 'https://data.sec.gov/api/xbrl/companyfacts/CIK' + cik + '.json')
    result = filing_data(symbol, cik, submissions, json.loads(raw), sr['received_at_utc'])
    # Indexes locate facts within the current response and may shift as unrelated facts change.
    business = {k: {f: v for f, v in m.items() if not f.endswith('row_index')}
                for k, m in result['metrics'].items()}
    version = digest(packed([result['filing'], business]).encode())
    with db:
        clocks = observe(db, source, result['filing']['accession'], version, fr['received_at_utc'])
        mark_initialized(db, source)
    return {**result, **clocks, 'sources': {'submissions': sr, 'companyfacts': fr}}


def feed_items(raw, source_url, symbol):
    items = ElementTree.fromstring(raw).findall('channel/item')
    if not items:
        raise ValueError('Unrecognized issuer feed')
    for item in items:
        url, title = (item.findtext(k, '').strip() for k in ('link', 'title'))
        if (not title or urlsplit(url).scheme != 'https' or
                urlsplit(url).netloc != urlsplit(source_url).netloc):
            raise ValueError('Unexpected issuer article URL or missing title')
        published = parsedate_to_datetime(item.findtext('pubDate', ''))
        if published.tzinfo is None:
            raise ValueError('Missing issuer article timezone')
        # Hash the full publisher-provided item so a body-only or metadata revision is visible.
        version = digest(ElementTree.tostring(item, encoding='utf-8').strip())
        modified = item.findtext('modDate')
        updated = parsedate_to_datetime(modified) if modified else None
        if updated and updated.tzinfo is None:
            raise ValueError('Missing issuer update timezone')
        event = classify_opportunity_catalyst({'symbols': [symbol], 'headline': title}, symbol)
        yield dict(symbol=symbol, url=url, headline=title, published_at_utc=stamp(published), version=version,
                   publisher_updated_at_utc=stamp(updated) if updated else None,
                   event_type=event['event_type'], direction=event['direction'], reason=event['reason'],
                   classifier_eligible=event['eligible'], consensus_surprise=None)


def news(db, symbol):
    source = FEEDS[symbol]
    raw, receipt = fetch(db, source)
    items = list(feed_items(raw, source, symbol))
    rows = []
    with db:
        for item in items:
            if max(item['published_at_utc'], item['publisher_updated_at_utc'] or '') > receipt['received_at_utc']:
                continue
            clocks = observe(db, source, item['url'], item['version'], receipt['received_at_utc'])
            db.execute('INSERT OR IGNORE INTO classifications VALUES (?,?,?)', (item['version'], CLASSIFIER, now()))
            classified = db.execute('SELECT ready FROM classifications WHERE version=? AND pipeline=?',
                                    (item['version'], CLASSIFIER)).fetchone()[0]
            rows.append({**item, **clocks, 'classifier_version': CLASSIFIER,
                         'available_at_utc': max(clocks['available_at_utc'], classified)})
        if rows:
            mark_initialized(db, source)
    return rows, receipt


class TableRows(HTMLParser):
    """Collect visible cells from issuer HTML tables in source order."""

    def __init__(self):
        super().__init__()
        self.tables = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        if tag == 'table':
            self.stack.append({'rows': [], 'row': None, 'cell': None})
        elif self.stack:
            top = self.stack[-1]
            if tag == 'tr':
                top['row'] = []
            elif tag in ('td', 'th') and top['row'] is not None:
                top['cell'] = []
            elif tag == 'br' and top['cell'] is not None:
                top['cell'].append(' ')

    def handle_data(self, data):
        if self.stack and self.stack[-1]['cell'] is not None:
            self.stack[-1]['cell'].append(data)

    def handle_endtag(self, tag):
        if not self.stack:
            return
        top = self.stack[-1]
        if tag in ('td', 'th') and top['cell'] is not None:
            value = ' '.join(''.join(top['cell']).split())
            if value:
                top['row'].append(value)
            top['cell'] = None
        elif tag == 'tr' and top['row'] is not None:
            if top['row']:
                top['rows'].append(top['row'])
            top['row'] = top['cell'] = None
        elif tag == 'table':
            self.tables.append(self.stack.pop()['rows'])


def nvidia_release(raw):
    """Accept only the explicitly labelled GAAP issuer summary and like-quarter columns."""
    from scripts.audit_610_sec import VisibleText

    page = raw.decode('utf-8')
    text = VisibleText()
    text.feed(page)
    end_match = re.search(r'reported revenue for the (first|second|third|fourth) quarter ended '
                          r'([A-Za-z]+ [0-9]{1,2}, [0-9]{4})', text.text(), re.I)
    if not end_match:
        raise ValueError('Unrecognized earnings period')
    report_end = datetime.strptime(end_match[2], '%B %d, %Y').date().isoformat()
    parser = TableRows()
    parser.feed(page)
    tables = [rows for rows in parser.tables if rows and rows[0] == ['GAAP']]
    if len(tables) != 1 or len(tables[0]) < 3:
        raise ValueError('Unique GAAP table missing')
    header = tables[0][1]
    quarter = re.compile(r'Q([1-4]) FY(\d{2})')
    if len(header) != 6 or header[-2:] != ['Q/Q*', 'Y/Y*'] or header[0] != '($ in billions, except earnings per share)':
        raise ValueError('Unrecognized GAAP table header or scale')
    current, prior = quarter.fullmatch(header[1]), quarter.fullmatch(header[3])
    if (not current or not prior or current[1] != prior[1] or int(current[2]) - int(prior[2]) != 1
            or ['first','second','third','fourth'][int(current[1])-1] != end_match[1].lower()):
        raise ValueError('Unrecognized comparable GAAP periods')
    figures = {}
    labels = {'Revenue': 'revenue', 'Operating income': 'operating_income', 'Net income': 'net_income'}
    for row in tables[0][2:]:
        if row[0] not in labels:
            continue
        if len(row) != 6 or not all(re.fullmatch(r'\$[0-9]+(?:\.[0-9]+)?', row[i]) for i in (1,3)):
            raise ValueError('Unrecognized currency cell')
        pct = re.fullmatch(r'(-?[0-9]+(?:\.[0-9]+)?)\s*%', row[-1])
        if not pct or labels[row[0]] in figures:
            raise ValueError('Ambiguous issuer-reported YoY')
        figures[labels[row[0]]] = dict(unit='USD billions', value=float(row[1][1:]), prior_year_value=float(row[3][1:]),
                                       yoy_pct=float(pct[1]), yoy_basis='issuer_reported_from_unrounded_amounts')
    if figures.keys() != set(FIELDS):
        raise ValueError('Incomplete summary metrics')
    return dict(report_end=report_end, fiscal_quarter=header[1], comparison_quarter=header[3],
                accounting_basis='GAAP', metrics=figures, consensus_surprise=None)


def earnings_release(db, articles):
    pattern = re.compile(r'/news/nvidia-announces-financial-results-for-(?:first|second|third|fourth)-quarter-fiscal-\d{4}$')
    candidates = [r for r in articles if r['symbol'] == 'NVDA' and pattern.fullmatch(urlsplit(r['url']).path)]
    if not candidates:
        return []
    item = max(candidates, key=lambda r: r['published_at_utc'])
    raw, receipt = fetch(db, item['url'])
    data = nvidia_release(raw)
    if data['report_end'] > item['published_at_utc'][:10]:
        raise ValueError('Report period ends after publication')
    # A changed page footer must not re-issue an unchanged earnings figure.
    version = digest(packed([item['published_at_utc'], data]).encode())
    source = 'earnings-release:NVDA'
    with db:
        clocks = observe(db, source, item['url'], version, receipt['received_at_utc'])
        mark_initialized(db, source)
    return [dict(symbol='NVDA', status='available', url=item['url'], published_at_utc=item['published_at_utc'],
                 source=receipt, **clocks, **data)]


def evidence_at(archive, cutoff):
    """Return the most recent fully produced snapshot that existed by a decision."""
    at = stamp(aware(cutoff)) if isinstance(cutoff, str) else stamp(cutoff)
    path = Path(archive) / 'archive.sqlite3'
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        row = db.execute('SELECT report FROM snapshots WHERE completed<=? ORDER BY completed DESC LIMIT 1',
                         (at,)).fetchone()
    return json.loads(zlib.decompress(row[0])) if row else None


def atomic_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as f:
        json.dump(report, f, indent=2, allow_nan=False)
        f.write('\n')
    os.replace(f.name, path)


def collect(archive, symbols):
    companies, issuer_news, feeds = [], [], []
    archive.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (archive / '.capture.lock').open('a') as lock, closing(sqlite3.connect(archive / 'archive.sqlite3')) as db:
        fcntl.flock(lock, fcntl.LOCK_EX)
        setup(db)
        for symbol in symbols:
            try:
                companies.append(company(db, symbol))
            except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
                companies.append(dict(symbol=symbol, status='unavailable', error=f'{type(exc).__name__}: {exc}'))
            time.sleep(.22)
        for symbol, url in FEEDS.items():
            if symbol not in symbols:
                continue
            try:
                rows, source = news(db, symbol)
                issuer_news.extend(rows)
                feeds.append(dict(symbol=symbol, status='available', **source, count=len(rows)))
            except (OSError, ValueError, KeyError, TypeError, ElementTree.ParseError) as exc:
                feeds.append(dict(symbol=symbol, url=url, status='unavailable', error=f'{type(exc).__name__}: {exc}'))
        try:
            releases = earnings_release(db, issuer_news)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            releases = [dict(symbol='NVDA', status='unavailable', error=f'{type(exc).__name__}: {exc}')]
        result = dict(schema_version=1, captured_at_utc=now(), sec_api_documentation=API_DOCUMENTATION,
                      company_count=len(companies), available_company_count=sum(c['status'] == 'available' for c in companies),
                      coverage_policy='Latest report end and latest acceptance for that period in returned periodic filings; '
                                      '10-Q quarterly, 10-K/20-F annual. Financial context may lag newer earnings releases or 6-Ks.',
                      comparison_policy='Same filing, taxonomy, concept, unit and like-length period one year earlier. '
                                        'YoY percentage is null for a missing or nonpositive prior value.',
                      consensus_policy='No timestamped analyst consensus or validated earnings surprise supplied.',
                      companies=companies, issuer_feeds=feeds, issuer_news=issuer_news, issuer_earnings=releases)
        with db:
            db.execute('INSERT INTO snapshots VALUES (?,?)', (result['captured_at_utc'], zlib.compress(packed(result).encode())))
        atomic_report(archive / 'latest.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, default=DEFAULT_ARCHIVE)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--symbols', nargs='+', default=PANEL, choices=CIKS)
    parser.add_argument('--as-of', help='Read an existing snapshot at an ISO timestamp with offset; skip the network.')
    args = parser.parse_args()
    if len(set(args.symbols)) != len(args.symbols):
        parser.error('Duplicate symbols')
    report = evidence_at(args.archive, args.as_of) if args.as_of else collect(args.archive, args.symbols)
    if report is None:
        parser.exit(1, 'No completed observation available by that time.\n')
    if args.output:
        public = dict(report, issuer_news=[{k: v for k, v in row.items() if k != 'headline'}
                                          for row in report['issuer_news']])
        atomic_report(args.output, public)
    print(json.dumps({k: report[k] for k in ('captured_at_utc', 'company_count', 'available_company_count')}))


if __name__ == '__main__':
    main()
