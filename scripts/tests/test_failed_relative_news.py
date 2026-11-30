from scripts.failed_relative_news import event_sides


def test_directions_respect_reaction_window_expiry_and_arriving_corrections():
    original = dict(symbol="TSLA", direction=-1, available_slot=2,
                    expires_slot=12, cancel_slot=7)
    correction = dict(symbol="TSLA", direction=1, available_slot=7, expires_slot=11)
    assert event_sides([original, correction]) == {
        ("TSLA", 3): -1, ("TSLA", 4): -1, ("TSLA", 5): -1,
        ("TSLA", 8): 1, ("TSLA", 9): 1, ("TSLA", 10): 1,
    }


def test_conflicting_or_unsigned_issuer_events_abstain():
    event = dict(symbol="NVDA", direction=1, available_slot=1, expires_slot=5)
    sources = [event, dict(event, direction=-1, expires_slot=4),
               dict(event, symbol="SNDK", direction=0)]
    assert event_sides(sources) == {("NVDA", 4): 1}
