"""Nondirectional review flags for issuer-linked headline or summary clauses."""

import re

from event_extraction import company_clauses

TRANSACTION = re.compile(
    r"\b(?:acquir\w*|acquisition|takeover|merger|buyout|deal|buying|purchase)\b", re.I
)
PENDING = re.compile(
    r"\b(?:eyes?|eying|eyeing|weighs?|consider\w*|explor\w*|in (?:advanced |early )?(?:talks|negotiations)|negotiat\w*|seeks?|propos\w*|discuss\w*|potential|nonbinding|non-binding|unsolicited bid)\b",
    re.I,
)
INQUIRY = re.compile(
    r"\b(?:probes?|probing|investigat\w*|inquir\w*|subpoena\w*)\b", re.I
)
AUTHORITY = re.compile(
    r"\b(?:congress\w*|lawmakers?|senat\w*|house democrats?|representatives?|regulators?|commission|competition authority|antitrust|attorneys? general|justice department|department of justice|DOJ|SEC|FTC|NHTSA|European Union)\b",
    re.I,
)


def event_status(row, symbol):
    """Flag a mentioned process; it establishes neither liability nor a return sign."""
    parts = company_clauses(
        {"headline": row.get("headline", ""), "text": row.get("summary", "")}, symbol
    )
    if any(INQUIRY.search(c) and AUTHORITY.search(c) for c in parts):
        return "regulatory_inquiry"
    if any(PENDING.search(c) and TRANSACTION.search(c) for c in parts):
        return "pending_transaction"
    return None
