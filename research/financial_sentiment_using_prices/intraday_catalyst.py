"""Extract reported issuer actions for intraday research using headline and summary.

The source's assertion of a completed action is not independent verification.
Only a comparison against earnings expectations or prior issuer guidance has
a fundamental sign. Other reported events leave the direction to price.
"""

from hashlib import sha256
import re

if __package__:
    from .event_extraction import COMPANY_NAMES, company_clauses
else:
    from event_extraction import COMPANY_NAMES, company_clauses

UNIVERSE = ("NVDA", "SNDK", "TSLA")
ALIASES = {
    s: re.compile(
        r"\b(?:" + "|".join(re.escape(n) for n in (s, *COMPANY_NAMES[s])) + r")\b", re.I
    )
    for s in UNIVERSE
}
LEGAL = re.compile(r"^\s*(?:Corporation|Corp\.?|Inc\.?)\b\.?\s*", re.I)
UNCERTAIN = re.compile(
    r"[?？]|\b(?:could|might|may|would|should|potential(?:ly)?|rumou?r\w*|unconfirmed|"
    r"reportedly|sources?\s+(?:say|said)|(?:expected|set|likely|poised) to|plans? to|"
    r"consider\w*|explor\w*|eyes?|eyeing|weighs?|negotiat\w*|in (?:advanced |early )?talks|"
    r"propos\w*|non[- ]?binding|if|whether|den(?:y|ies|ied)|not|never|didn['’]t)\b",
    re.I,
)
INQUIRY = re.compile(
    r"\b(?:investigat\w*|subpoena\w*|inquir\w*|prob(?:e|es|ing))\b", re.I
)
TRANSACTION = re.compile(
    r"\b(?:acquir\w*|acquisition|buyout|merger|deal|takeover|purchase)\b", re.I
)
COMMENT = re.compile(
    r"\b(?:share price|stock price|price targets?|stocks?|shares?)\b.{0,32}"
    r"\b(?:surge\w*|plung\w*|ris(?:e|es|ing)|rose|fall\w*|fell|jump\w*|"
    r"gain\w*|drop\w*|slid\w*|rall\w*|rebound\w*|declin\w*|selloff)\b",
    re.I,
)
METRIC = (
    r"(?:earnings per share|EPS|(?:adjusted |net |operating |gross )?profits?|"
    r"(?:operating |gross )margins?|revenues?|net income|earnings|sales|deliveries)"
)
REFERENCE = r"(?:(?:Wall Street|analysts?|street|market)(?:['’]s?)?\s+)?(?:consensus(?:\s+(?:expectations?|estimates?|forecast))?|expectations?|estimates?)"
POS = r"(?:beat(?:s)?|top(?:s|ped)?|exceed(?:s|ed)?|above|ahead of|surpass(?:es|ed)?)"
NEG = r"(?:miss(?:es|ed|ing)?|below|fell short of|falls? short of|lower than)"
REPORTED = r"(?:reports?|reported|posts?|posted|announces?|announced|records?|recorded|delivers?|delivered)"
PERIOD = r"(?:(?:its|Q[1-4]|FY\d*|20\d\d|fiscal|(?:first|second|third|fourth)(?:[- ]quarter)?|full[- ]year|annual|quarter(?:ly)?|adjusted|diluted|non[- ]GAAP)\s+)*"
FINANCIAL = re.compile(
    rf"^(?:{REPORTED}\s+{PERIOD}(?:(?:strong|record|preliminary|financial|operating|significant)\s+){{0,3}}(?:{METRIC}|results?)\b|"
    rf"{PERIOD}{METRIC}\b|(?:{POS}|{NEG})\s+(?:{METRIC}|{REFERENCE})\b|"
    r"(?:raises?|cuts?|lowers?|boosts?|revises?|trims?|issued?|issues|raised|lowered|increases?)\b.{0,64}\b(?:guidance|forecast|outlook)\b)",
    re.I,
)
SPENDING = r"(?:capital expenditur(?:e|es)|capex|operating expenses?|spending)"
GUIDE = re.compile(
    rf"^(?P<verb>raises?|raised|lifts?|lifted|increases?|increased|boosts?|boosted|cuts?|lowers?|lowered|trims?|trimmed|reduces?|reduced)\s+{PERIOD}(?P<metric>{METRIC}|{SPENDING})\s+(?:guidance|forecast|outlook)\b",
    re.I,
)
COMPARATORS = (
    re.compile(
        rf"^(?:{REPORTED}\s+)?{PERIOD}(?P<metric>{METRIC})\s+(?:(?:of|at)\s+)?(?:[-$\d.,%]+(?:\s*(?:million|billion|bn|[mb]|per share))?[, ]+)?(?P<comparison>{POS}|{NEG})\s+(?:the\s+)?{REFERENCE}\b",
        re.I,
    ),
    re.compile(
        rf"^(?P<comparison>{POS}|{NEG})\s+(?:the\s+)?(?P<metric>{METRIC})\s+{REFERENCE}\b",
        re.I,
    ),
    re.compile(
        rf"^(?P<comparison>{POS}|{NEG})\s+(?:the\s+)?{REFERENCE}\s+(?:for|on)\s+(?P<metric>{METRIC})\b",
        re.I,
    ),
)
AMOUNT = r"(?P<{s}currency>\$|USD\s*)?(?P<{s}val>-?\d[\d,]*(?:\.\d+)?)(?:\s*(?P<{s}unit>billion|million|thousand|bn|[bmk]|%))?"
NUMBERS = re.compile(
    rf"^(?:{REPORTED}\s+)?{PERIOD}(?P<metric>{METRIC})\s+(?:(?:of|at)\s+)?"
    + AMOUNT.format(s="a")
    + r"\s*[,;]?\s*(?:vs\.?|versus|compared (?:to|with))\s+"
    + AMOUNT.format(s="b")
    + rf"\s+{REFERENCE}\b",
    re.I,
)
PERSON_TOKEN = (
    r"(?!(?:its|former|interim|CEO|chief|president|board|plan|proposal|policy|"
    r"decision|agreement|contract|offer|role|candidate|request)\b)"
    r"(?-i:[A-ZÀ-ÖØ-Þ][^\W\d_]*(?:[’'\-][^\W\d_]+)*\.?)"
)
# Require a named person and the issuer's CEO role. A trailing subsidiary,
# different employer or attribution would change the meaning of the headline.
CEO_REINSTATEMENT = re.compile(
    r"^(?:board(?: of directors)?\s+)?(?:reinstates|(?:has\s+)?reinstated)\s+"
    rf"{PERSON_TOKEN}(?:\s+{PERSON_TOKEN}){{1,4}}\s+as\s+"
    r"(?:president(?:\s+and\s+|,\s*))?(?:CEO|chief executive officer)"
    r"(?:,?\s+and\s+(?:board director|board member|(?:a )?member of "
    r"(?:its |the )?board(?: of directors)?))?(?:,?\s+effective immediately)?[.!]?\s*\Z",
    re.I,
)
FACTS = (
    ("ceo_reinstatement", CEO_REINSTATEMENT),
    (
        "completed_transaction",
        re.compile(
            r"^(?:(?:has\s+)?(?:closed|completed)|closes|completes|finalizes|finalized)\s+(?:its\s+|the\s+|an?\s+)?(?:[\w$.,-]+\s+){0,4}(?:acquisition|merger|buyout)\b",
            re.I,
        ),
    ),
    (
        "signed_agreement",
        re.compile(
            r"^(?:(?:has\s+)?signed|signs|won|wins|secured|secures|entered into|enters into)\s+(?:(?:new|its|an?|the|definitive|binding|multi[- ]year|strategic|supply|commercial|licen[cs]ing|partnership|\$[\d.,]+|billion|million)\s+){0,6}(?:agreements?|contracts?)\b",
            re.I,
        ),
    ),
    (
        "product_release",
        re.compile(
            r"^(?:launch(?:es|ed)|unveils?|unveiled|introduces?|introduced|releases?|released|begins shipping|began shipping)\s+(?!.{0,65}\b(?:recall|investigation|campaign|conference|webcast|earnings call|filing|initiative|lawsuit|shares?|ETF)\b).{0,95}?\b(?:chip\w*|GPUs?|models?|platforms?|software|libraries|library|systems?|drives?|SSD\w*|tools?|service\w*|vehicles?|cars?|robotaxi\w*|truck\w*|batter(?:y|ies)|processors?|firmware|products?)\b",
            re.I,
        ),
    ),
    (
        "production_update",
        re.compile(
            r"^(?:begins?|began|starts?|started|commences?|commenced|confirms?|confirmed)\s+(?:(?:high[- ]volume|mass|commercial|volume|full[- ]scale)\s+)?production\s+of\b",
            re.I,
        ),
    ),
)
PREVIEW = re.compile(
    r"\b(?:conference call date|schedules? (?:its |an? )?earnings|"
    r"earnings (?:calendar|preview|call date)|sets? (?:an? |the )?date|"
    r"financial (?:model|framework)|revenue[- ]sharing model)\b",
    re.I,
)
NOT_FILING = re.compile(
    r"\b(?:forecast(?:s|ed)?|outlook|projection|expected|estimat(?:es?|ed)|"
    r"prediction|target|projected)\b",
    re.I,
)
REGULATORY = re.compile(
    r"\b(?:SEC|FTC|DOJ|NHTSA|EU|senat\w*|lawmakers?|congress\w*|"
    r"democrats?|republicans?|commission|agency|authorit\w*|"
    r"regulators?|attorneys? general|justice department|antitrust)\b",
    re.I,
)
FUTURE_OR_SIGNED = re.compile(
    r"\b(?:agreement to acquire|deal to acquire|agrees? to (?:acquire|buy|merge)|awaiting approval|subject to (?:approval|closing))\b",
    re.I,
)
COORDINATE = re.compile(
    r"\b(?:but|while|whereas)\b|(?:,\s*|\band\s+)(?=(?:raises?|cuts?|lowers?|reports?|posts?|EPS|revenues?|profits?|earnings|sales)\b)",
    re.I,
)


def _result(
    eligible,
    direction,
    event_type,
    reason,
    field=None,
    clause=None,
    reference=None,
    metric=None,
):
    return dict(
        eligible=eligible,
        direction=direction,
        event_type=event_type,
        reason=reason,
        evidence_field=field,
        evidence_sha256=sha256(clause.encode()).hexdigest() if clause else None,
        reference=reference,
        metric=metric,
        report_quarter=None,
        fiscal_event_key=None,
    )


def _issuer_predicate(clause, symbol):
    text = clause.strip().lstrip("$")
    subject = ALIASES[symbol].match(text)
    if not subject or any(ALIASES[s].search(text) for s in UNIVERSE if s != symbol):
        return None
    rest = LEGAL.sub("", text[subject.end() :].strip()).lstrip(" ,:")
    if rest.startswith(("'s ", "’s ")):
        rest = rest[3:]
        # Only the issuer's metric or its own board can supply the predicate.
        own_board_reinstatement = rest.casefold().startswith(
            "board "
        ) and CEO_REINSTATEMENT.fullmatch(rest)
        if not own_board_reinstatement and not re.match(
            rf"^{PERIOD}{METRIC}\b", rest, re.I
        ):
            return None
    return rest


def _comparisons(predicate):
    for piece in COORDINATE.split(predicate):
        piece = piece.strip(" ,")
        guide = GUIDE.match(piece)
        if guide:
            metric = guide["metric"].lower()
            sign = (
                -1
                if guide["verb"].lower().startswith(("cut", "lower", "trim", "reduc"))
                else 1
            )
            if re.fullmatch(SPENDING, metric, re.I):
                sign = 0
            yield "guidance_revision", "prior_issuer_guidance", metric, sign
        for pattern in COMPARATORS:
            match = pattern.match(piece)
            if match:
                sign = 1 if re.fullmatch(POS, match["comparison"], re.I) else -1
                metric = match["metric"].lower()
                kind = (
                    "operating_comparison"
                    if metric == "deliveries"
                    else "earnings_comparison"
                )
                yield kind, "analyst_estimates", metric, sign
                break
        pair = NUMBERS.match(piece)
        if (
            pair
            and (pair["acurrency"] or "").strip().upper()
            == (pair["bcurrency"] or "").strip().upper()
        ):
            if (pair["aunit"] or "").lower() == (pair["bunit"] or "").lower():
                a, b = (float(pair[k].replace(",", "")) for k in ("aval", "bval"))
                yield (
                    "earnings_comparison",
                    "analyst_estimates",
                    pair["metric"].lower(),
                    (a > b) - (a < b),
                )


def _quarter(clause):
    period = re.search(
        r"\b(?:Q([1-4])|(first|second|third|fourth)[- ]quarter)\s+"
        r"(?:of\s+)?(?:fiscal\s+)?(?:FY\s*)?(20\d\d)\b",
        clause,
        re.I,
    )
    if not period:
        return None
    number = period[1] or str(
        ("first", "second", "third", "fourth").index(period[2].lower()) + 1
    )
    return f"{period[3]}Q{number}"


def classify_catalyst(row, symbol):
    """Classify one tagged issuer; fields are JSON-safe and contain no source prose."""
    if symbol not in UNIVERSE or symbol not in (row.get("symbols") or []):
        return _result(False, 0, "unclassified", "issuer_not_tagged")
    headline = row.get("headline") or ""
    if not headline or row.get("headline_truncated"):
        return _result(False, 0, "unclassified", "incomplete_headline")
    if not ALIASES[symbol].search(headline):
        return _result(False, 0, "unclassified", "issuer_not_in_headline")
    if INQUIRY.search(headline) and REGULATORY.search(headline):
        return _result(
            False,
            0,
            "regulatory_review",
            "inquiry_requires_review",
            "headline",
            headline,
        )
    if UNCERTAIN.search(headline) or FUTURE_OR_SIGNED.search(headline):
        kind = "pending_transaction" if TRANSACTION.search(headline) else "uncertain"
        return _result(False, 0, kind, "conditional_or_unsettled", "headline", headline)
    if PREVIEW.search(headline):
        return _result(
            False,
            0,
            "preview_or_framework",
            "no_current_operating_release",
            "headline",
            headline,
        )
    if COMMENT.search(headline):
        return _result(
            False, 0, "market_recap", "price_commentary", "headline", headline
        )
    predicate = _issuer_predicate(headline, symbol)
    if not predicate:
        return _result(False, 0, "unclassified", "ambiguous_or_external_subject")
    headline_facts = [kind for kind, pattern in FACTS if pattern.match(predicate)]
    financial = FINANCIAL.match(predicate) or GUIDE.match(predicate)
    if financial and not re.match(
        rf"^(?:{REPORTED}|raises?|cuts?|issues?|lowers?|boosts?|reduces?|increases?)\b",
        predicate,
        re.I,
    ):
        # A metric as the subject can describe an estimate, an unresolved outlook,
        # an analyst question, or an already reported change. Only the latter qualifies.
        factual_move = re.search(
            r"\b(?:grew|rose|fell|decline[sd]?|increase[sd]?|surge[sd]?)\b",
            predicate,
            re.I,
        )
        financial = bool(
            list(_comparisons(predicate))
            or (factual_move and not NOT_FILING.search(predicate))
        )
    if not financial and not headline_facts:
        return _result(False, 0, "unclassified", "no_confirmed_issuer_action")
    if financial:
        # Secondary text can qualify an explicitly financial issuer headline.
        # Only another issuer-led clause is used; pronouns do not resolve attribution.
        parts = [("headline", headline, predicate)]
        if not row.get("summary_truncated"):
            for clause in company_clauses({"text": row.get("summary", "")}, symbol):
                pred = _issuer_predicate(clause, symbol)
                if pred and not UNCERTAIN.search(clause):
                    parts.append(("summary", clause, pred))
        interpretations = [
            (kind, ref, metric, sign, field, clause)
            for field, clause, pred in parts
            for kind, ref, metric, sign in _comparisons(pred)
        ]
        signed = [item for item in interpretations if item[3]]
        if len({item[3] for item in signed}) > 1:
            return _result(
                False,
                0,
                "mixed_fundamentals",
                "conflicting_issuer_comparisons",
                "headline",
                headline,
            )
        if interpretations:
            kind, ref, metric, sign, field, clause = (signed or interpretations)[0]
            result = _result(
                True,
                sign,
                kind,
                "reported_issuer_comparison",
                field,
                clause,
                ref,
                metric,
            )
            quarter = _quarter(headline) or _quarter(clause)
            if quarter:
                result["report_quarter"] = quarter
                result["fiscal_event_key"] = f"{symbol}:{quarter}:{kind}"
            return result
        return _result(
            True,
            0,
            "financial_disclosure",
            "no_verified_comparison",
            "headline",
            headline,
        )
    return _result(
        True, 0, headline_facts[0], "reported_issuer_action", "headline", headline
    )
