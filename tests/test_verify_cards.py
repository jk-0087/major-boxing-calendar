from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from scripts.verify_cards import extract, fetch, review

NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)
HTML = "<main>Fox vs King<p>DAZN main card 7:00 pm</p><p>WBO world title</p></main>"


def card(days):
    start = NOW + timedelta(days=days)
    return dict(uid="stable", title="Fox vs King", sequence=1, status="Official",
                fighters={"red": "Fox", "blue": "King"}, venue={}, broadcast={}, titles=[],
                main_card=["Fox vs King"], main_card_start={"value": start.isoformat()},
                end={"value": (start + timedelta(hours=4)).isoformat()},
                sources=[{"url": "https://queensberry.co.uk/pages/fox-king"}])


def test_review_frequency_and_transition_into_fight_week():
    events = [card(16)]
    read = Mock(return_value=HTML)
    state, rows = review(events, {}, NOW, read)
    assert rows[0]["baseline"]
    assert not review(events, state, NOW + timedelta(days=6), read)[1]
    state, rows = review(events, state, NOW + timedelta(days=7), read)
    assert rows[0]["changes"] == {}
    state, rows = review(events, state, NOW + timedelta(days=9), read)
    assert rows and not review(events, state, NOW + timedelta(days=9, hours=3), read)[1]
    assert review(events, state, NOW + timedelta(days=10), read)[1]
    assert read.call_count == 4


def test_diffs_are_review_only_and_failures_preserve_snapshot():
    event = card(4)
    before = deepcopy(event)
    state, _ = review([event], {}, NOW, lambda url: HTML)
    retry, rows = review([event], state, NOW + timedelta(days=1), lambda url: "Access denied")
    assert retry == state and rows[0]["error"]
    changed = """Fox vs King postponed. Main card 9:00 pm on Netflix.
    New Arena. IBF championship. Taylor vs Smith."""
    _, rows = review([event], retry, NOW + timedelta(days=1), lambda url: changed)
    assert rows[0]["status_warning"]
    assert set(rows[0]["changes"]) == {"status", "timing", "broadcast", "venue", "titles", "bouts"}
    assert rows[0]["changes"]["timing"]["removed"]
    assert event == before


def test_no_false_cancellation_from_history_or_cookie_banner():
    page = HTML.replace("</main>", "<p>Withdrawing consent</p><p>In early 2025, King withdrew.</p></main>")
    assert "status" not in extract(page, card(1))


def test_review_ignores_completed_and_cancelled_cards():
    read = Mock()
    assert review([card(-2), dict(card(3), status="Cancelled")], {}, NOW, read) == ({}, [])
    read.assert_not_called()


def test_untrusted_primary_host_is_not_fetched():
    with pytest.raises(ValueError):
        fetch("https://queensberry.co.uk.example.org/")
