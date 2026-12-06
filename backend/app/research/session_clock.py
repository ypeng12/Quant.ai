"""Exchange session hours for five-minute US equities research ledgers."""

from datetime import timedelta
from zoneinfo import ZoneInfo

FIVE_MINUTES = timedelta(minutes=5)
NY = ZoneInfo("America/New_York")


def session_bounds(day):
    import exchange_calendars as xcals

    calendar = xcals.get_calendar("XNYS")
    key = day.isoformat()
    if not calendar.is_session(key):
        raise ValueError("The requested date is not an XNYS trading session")
    opening = calendar.session_open(key).to_pydatetime().astimezone(NY)
    closing = calendar.session_close(key).to_pydatetime().astimezone(NY)
    return opening, closing, (closing - opening) // FIVE_MINUTES - 1


def scheduled_exit_reason(session_exit_slot):
    minute = 9 * 60 + 30 + 5 * session_exit_slot
    return f"scheduled_{minute // 60:02d}{minute % 60:02d}"


def validate_session_cutoff(as_of_slot, session_exit_slot):
    if type(session_exit_slot) is not int or not 24 < session_exit_slot <= 77:
        raise ValueError("Invalid scheduled session exit")
    if type(as_of_slot) is not int or not -1 <= as_of_slot <= session_exit_slot:
        raise ValueError("Invalid five-minute cutoff for the scheduled session")
