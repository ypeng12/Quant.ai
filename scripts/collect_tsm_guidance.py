"""Cross-check one TSMC quarter against the preceding quarter's management guidance.

Run independently of the market scanner. Requires Python 3.11+ and pypdf.
All full PDFs and HTML and their true receipt timestamps are retained privately.
"""
import argparse
from contextlib import closing
from datetime import datetime
from decimal import Decimal
import fcntl
from html.parser import HTMLParser
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import urljoin, urlsplit
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.collect_issuer_evidence import (DEFAULT_ARCHIVE, TableRows, atomic_report, digest, evidence_at,
                                            fetch, mark_initialized, now, observe, packed, setup)

DEFAULT = DEFAULT_ARCHIVE.parent / 'tsm_guidance'
BASE = 'https://investor.tsmc.com/english/quarterly-results/'
ORDINAL = ('first', 'second', 'third', 'fourth')
LABELS = {'revenue': 'Net Revenue (US$ billion)', 'gross_margin': 'Gross Margin', 'operating_margin': 'Operating Margin'}
NUMBER = r'([0-9]+(?:\.[0-9]+)?)'


class ReleaseLink(HTMLParser):
    def __init__(self):
        super().__init__()
        self.href = None
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.href = dict(attrs).get('href')

    def handle_data(self, data):
        if self.href and data.strip() == 'Earnings Release':
            self.links.append(self.href)

    def handle_endtag(self, tag):
        if tag == 'a':
            self.href = None


def quarter_offset(year, quarter, delta):
    y, index = divmod(year * 4 + quarter - 1 + delta, 4)
    return y, index + 1


def label(year, quarter):
    return f'{quarter}Q{year%100:02d}'


def period(db, year, quarter):
    from pypdf import PdfReader

    url = f'{BASE}{year}/q{quarter}'
    raw, page_source = fetch(db, url)
    html = raw.decode('utf-8')
    links, parser = ReleaseLink(), TableRows()
    links.feed(html)
    parser.feed(html)
    tables = [t for t in parser.tables if t[:2] == [[label(year,quarter),label(*quarter_offset(year,quarter,1))],
                                                    ['Actual','Guidance','Guidance']]]
    if len(tables) != 1 or len(links.links) != 1:
        raise ValueError('Missing unique dated guidance table or earnings release')
    rows = {r[0]: r[1:] for r in tables[0][2:]}
    if any(len(rows.get(k, ())) != 3 for k in LABELS.values()):
        raise ValueError('Incomplete guidance table')
    release_url = urljoin(url, links.links[0])
    if urlsplit(release_url).netloc != 'investor.tsmc.com' or not release_url.startswith('https:') or not release_url.endswith('.pdf'):
        raise ValueError('Unexpected issuer PDF')
    pdf, pdf_source = fetch(db, release_url)
    for src in (page_source, pdf_source):
        src['first_received_at_utc'] = db.execute('SELECT min(received) FROM polls WHERE url=? AND sha=? AND status=200',
                                                  (src['url'],src['sha256'])).fetchone()[0]
    text = ' '.join(PdfReader(BytesIO(pdf)).pages[0].extract_text().split())
    first = re.match(r'([A-Za-z]+ [0-9]{1,2}, [0-9]{4}) TSMC Page', text)
    if not first:
        raise ValueError('Missing release date on original PDF')
    published = datetime.strptime(first[1], '%B %d, %Y').date().isoformat()
    return dict(rows=rows, text=text, published=published, sources={'issuer_page':page_source, 'release_pdf':pdf_source})


def matched(pattern, text):
    found = re.findall(pattern, text, re.I)
    if len(found) != 1:
        raise ValueError('Missing or ambiguous financial evidence: ' + pattern)
    return found[0]


def compare(prior, current, year, quarter):
    period = ORDINAL[quarter-1] + ' quarter'
    if f'management expects the overall performance for {period} {year} to be as follows' not in prior['text'].lower():
        raise ValueError('Prior PDF guidance does not identify the expected fiscal quarter')
    end = matched(period+r' ended ([A-Za-z]+ [0-9]{1,2}, [0-9]{4})', current['text'])
    end = datetime.strptime(end, '%B %d, %Y').date()
    if end.year != year or end.month != quarter * 3 or not prior['published'] < end.isoformat() < current['published']:
        raise ValueError('Issuer guidance, quarter end and result dates do not match')
    if 'All figures were prepared in accordance with TIFRS on a consolidated basis.' not in current['text']:
        raise ValueError('Unexpected accounting basis')
    pdf_ranges = {
        'revenue': matched(r'Revenue is expected to be between US\$'+NUMBER+r' billion and US\$'+NUMBER+r' billion',prior['text']),
        'gross_margin': matched('Gross profit margin is expected to be between '+NUMBER+'% and '+NUMBER+'%',prior['text']),
        'operating_margin': matched('Operating profit margin is expected to be between '+NUMBER+'% and '+NUMBER+'%',prior['text']),
    }
    actuals = dict(revenue=matched(r'In US dollars, '+period+r' revenue was \$'+NUMBER+' billion', current['text']),
                   gross_margin=matched(r'Gross margin for the quarter was '+NUMBER+'%', current['text']),
                   operating_margin=matched(r'operating margin was '+NUMBER+'%', current['text']))
    results = {}
    for key, name in LABELS.items():
        low, high = map(Decimal, pdf_ranges[key])
        actual = Decimal(actuals[key])
        table = current['rows'][name]
        for entry in (prior['rows'][name][2],table[1]):
            if tuple(map(Decimal, entry.replace('%','').split('-'))) != (low,high):
                raise ValueError('Published guidance differs across issuer records')
        if Decimal(table[0].replace('%','')) != actual or low > high:
            raise ValueError('Issuer actual or range is inconsistent')
        side = 'above' if actual > high else 'below' if actual < low else 'within'
        gap = actual-high if side=='above' else actual-low if side=='below' else Decimal(0)
        results[key] = dict(unit='USD billions' if key=='revenue' else 'percent',
                            actual=float(actual), guidance_low=float(low), guidance_high=float(high),
                            outcome=side, gap_from_range=float(gap),
                            gap_unit='USD billions' if key=='revenue' else 'percentage points')
        if key=='revenue' and side != 'within':
            boundary = high if side == 'above' else low
            results[key]['gap_pct_of_crossed_bound'] = round(float(100*gap/boundary),4) if boundary else None
    # Publish only explicit separately stated currency-specific rates; declines must retain the sign.
    def rate(pattern):
        direction, magnitude = matched(pattern, current['text'])
        return float(magnitude) * (1 if direction.lower() == 'increased' else -1)
    usd_yoy = rate(r'In US dollars, '+period+r' revenue was \$[0-9.]+ billion, which (increased|decreased) '+NUMBER+r'% year-over-year')
    ntd_yoy = rate('Year-over-year, '+period+' revenue (increased|decreased) '+NUMBER+'%')
    return dict(symbol='TSM',issuer='Taiwan Semiconductor Manufacturing Company Limited',cik='0001046179',
                report_end=end.isoformat(), management_guidance_publication_date=prior['published'],
                actual_publication_date=current['published'], published_time_of_day=None, analyst_consensus=None,
                comparison_basis='Issuer management guidance for the same quarter. TIFRS consolidated results. '
                                 'Revenue in USD billions, margins as percentages.',
                metrics=results, revenue_yoy_pct_by_currency={'USD':usd_yoy,'TWD':ntd_yoy})


def collect(archive, year, quarter):
    archive.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (archive/'.capture.lock').open('a') as lock, closing(sqlite3.connect(archive/'archive.sqlite3')) as db:
        fcntl.flock(lock, fcntl.LOCK_EX)
        setup(db)
        prior = period(db, *quarter_offset(year, quarter,-1))
        current = period(db, year, quarter)
        result = compare(prior,current,year,quarter)
        version = digest(packed(result).encode())
        first_all = max(s['first_received_at_utc'] for p in (prior,current) for s in p['sources'].values())
        with db:
            clocks = observe(db,'TSM:management-guidance',result['report_end'],version,first_all)
            mark_initialized(db,'TSM:management-guidance')
            result.update(**clocks, captured_at_utc=now(), sources={'prior_guidance':prior['sources'],'actual':current['sources']},
                          historical_pipeline_receipt_verified=False)
            db.execute('INSERT INTO snapshots VALUES (?,?)', (result['captured_at_utc'],zlib.compress(packed(result).encode())))
        atomic_report(archive/'latest.json',result)
        return result


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--archive',type=Path,default=DEFAULT)
    ap.add_argument('--year',type=int)
    ap.add_argument('--quarter',type=int,choices=(1,2,3,4))
    ap.add_argument('--as-of')
    ap.add_argument('--output',type=Path)
    a = ap.parse_args()
    if not a.as_of and (not a.year or not a.quarter):
        ap.error('Provide a fiscal --year and --quarter, or read an existing observation using --as-of.')
    result = evidence_at(a.archive,a.as_of) if a.as_of else collect(a.archive,a.year,a.quarter)
    if result is None:
        ap.exit(1,'No completed observation available by that time.\n')
    if a.output:
        atomic_report(a.output,result)
    print(json.dumps({k: result[k] for k in ('symbol','report_end','available_at_utc','metrics')}))
