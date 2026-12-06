from copy import deepcopy

import pytest

from scripts.collect_tsm_guidance import compare, quarter_offset


def example():
    rows = {'Net Revenue (US$ billion)': ['12.20','10.0-12.0','10.0-12.0'],
            'Gross Margin': ['66%','65%-67%','65%-67%'],
            'Operating Margin': ['59%','55%-58%','55%-58%']}
    prior = dict(rows=deepcopy(rows),published='2026-07-16',
                 text=('management expects the overall performance for third quarter 2026 to be as follows. '
                       'Revenue is expected to be between US$10 billion and US$12 billion. '
                       'Gross profit margin is expected to be between 65% and 67%. '
                       'Operating profit margin is expected to be between 55% and 58%.'))
    current = dict(rows=rows,published='2026-10-15',
                   text=('third quarter ended September 30, 2026. Year-over-year, third quarter revenue increased 5%. '
                         'All figures were prepared in accordance with TIFRS on a consolidated basis. '
                         'In US dollars, third quarter revenue was $12.20 billion, which decreased 1.1% year-over-year. '
                         'Gross margin for the quarter was 66%, operating margin was 59%.'))
    return prior, current


def test_matches_original_guidance_units_and_currency_specific_yoy():
    out = compare(*example(),2026,3)
    assert out['metrics']['revenue']['gap_from_range'] == 0.2
    assert out['metrics']['gross_margin']['outcome'] == 'within'
    assert out['metrics']['operating_margin']['gap_unit'] == 'percentage points'
    assert out['revenue_yoy_pct_by_currency'] == {'USD':-1.1,'TWD':5}
    assert out['analyst_consensus'] is None
    assert quarter_offset(2026,1,-1) == (2025,4)


def test_refuses_revised_retrospective_guidance_or_late_publication():
    prior,current = example()
    current['rows']['Net Revenue (US$ billion)'][1] = '10-14'
    with pytest.raises(ValueError,match='differs'):
        compare(prior,current,2026,3)
    prior,current = example()
    prior['published'] = '2026-10-17'
    with pytest.raises(ValueError,match='dates'):
        compare(prior,current,2026,3)
