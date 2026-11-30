"""Apply the frozen 610 event grammar to the expanded research panel.

The three-stock branch remains the original classifier. The other issuers use a
private instance of the same module with its issuer patterns and clause selector
bound once at import. Neither branch changes the source evidence being hashed.
"""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import re

if __package__:
    from . import event_extraction, intraday_catalyst
else:
    import event_extraction
    import intraday_catalyst

# Longest names are matched first so the remaining text starts with the predicate.
# Only issuer/group names are accepted. E.g. AWS, Android, and JPMorgan analyst
# recommendations about another company cannot create that company's disclosure.
NAMES = {
    "AAPL": ("Apple",),
    "AMD": ("Advanced Micro Devices",),
    "AMZN": ("Amazon.com", "Amazon"),
    "AVGO": ("Broadcom",),
    "BAC": ("Bank of America",),
    "COIN": ("Coinbase Global", "Coinbase"),
    "CRM": ("Salesforce.com", "Salesforce"),
    "GOOGL": ("Alphabet",),
    "HOOD": ("Robinhood Markets", "Robinhood"),
    "INTC": ("Intel",),
    "JPM": ("JPMorgan Chase & Co.", "JPMorgan Chase", "JPMorgan", "J.P. Morgan Chase"),
    "MARA": ("MARA Holdings", "Marathon Digital Holdings", "Marathon Digital"),
    "META": ("Meta Platforms", "Meta"),
    "MSFT": ("Microsoft",),
    "MU": ("Micron Technology", "Micron"),
    "NFLX": ("Netflix",),
    "NVDA": ("Nvidia",),
    "ORCL": ("Oracle",),
    "PLTR": ("Palantir Technologies", "Palantir"),
    "SMCI": ("Super Micro Computer", "Supermicro"),
    "SNDK": ("SanDisk",),
    "TSLA": ("Tesla",),
    "TSM": (
        "Taiwan Semiconductor Manufacturing Company",
        "Taiwan Semiconductor Manufacturing",
        "TSMC",
    ),
    "UBER": ("Uber Technologies", "Uber"),
}
AMBIGUOUS_TICKERS = {"COIN", "CRM", "HOOD", "MARA", "META", "MU"}
PROPER_CASE = {"Apple", "Intel", "Meta", "Oracle", "Uber", "Micron"}


def _issuer_pattern(symbol, names):
    # Company names which are also ordinary words require proper-case spelling.
    aliases = [
        re.escape(name) if name in PROPER_CASE else "(?i:" + re.escape(name) + ")"
        for name in sorted(names, key=len, reverse=True)
    ]
    # Ambiguous ticker-only mentions use the issuer name or abstain.
    if symbol not in AMBIGUOUS_TICKERS:
        aliases.append(re.escape(symbol))
    return re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(aliases) + r")(?![A-Za-z0-9])")


PATTERNS = {s: _issuer_pattern(s, names) for s, names in NAMES.items()}


def _wide_company_clauses(article, symbol):
    return [unit[3] for unit in event_extraction._units(article, PATTERNS[symbol])]


def _wide_classifier():
    # Loading a separate instance keeps the archived three-stock reference
    # immutable even if the branches run concurrently in the same process.
    name = ".".join(filter(None, (__package__, "_opportunity_event_grammar")))
    spec = spec_from_file_location(name, Path(intraday_catalyst.__file__))
    kernel = module_from_spec(spec)
    spec.loader.exec_module(kernel)
    kernel.UNIVERSE = tuple(NAMES)
    kernel.ALIASES = PATTERNS
    kernel.company_clauses = _wide_company_clauses
    return kernel.classify_catalyst


_classify_wide = _wide_classifier()


SCHEDULED_RELEASE = re.compile(
    r"\b(?:earnings|results)\s+(?:(?:release|announcement)\s+)?"
    r"(?:date|calendar|conference call|webcast)\b",
    re.I,
)
OUTSIDE_FORECAST = re.compile(
    r"\b(?:raises?|cuts?|lowers?|boosts?|revises?|updates?)\b[^.;:]{0,75}"
    r"\b(?:Brent|WTI|crude|oil price|gold price|commodity prices?|GDP|"
    r"inflation|interest rates?|S&P 500|benchmark index)\b[^.;:]{0,45}"
    r"\b(?:forecasts?|outlooks?|targets?)\b",
    re.I,
)
NONPRODUCT = re.compile(
    r"\b(?:recruitment|hiring|fundraising) drive\b|"
    r"\b(?:issues?|releases?|publishes?) (?:an? |its )?(?:(?:preliminary|final|incident) )?report on\b",
    re.I,
)


def classify_opportunity_catalyst(article, symbol):
    if symbol in intraday_catalyst.UNIVERSE:
        return intraday_catalyst.classify_catalyst(article, symbol)
    result = _classify_wide(article, symbol)
    if not result["eligible"]:
        return result
    title = article["headline"]
    kind = result["event_type"]
    if kind == "financial_disclosure" and SCHEDULED_RELEASE.search(title):
        return intraday_catalyst._result(
            False,
            0,
            "preview_or_framework",
            "scheduled_release_only",
            "headline",
            title,
        )
    if kind == "financial_disclosure" and OUTSIDE_FORECAST.search(title):
        return intraday_catalyst._result(
            False,
            0,
            "external_market_forecast",
            "forecast_about_another_asset",
            "headline",
            title,
        )
    if kind == "product_release" and NONPRODUCT.search(title):
        return intraday_catalyst._result(
            False, 0, "nonproduct_announcement", "no_product_launch", "headline", title
        )
    return result
