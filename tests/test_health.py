from datetime import date
from unittest.mock import Mock, patch

import pytest

from scripts.discover import merge_staged_events, update_source_health, update_existing
from scripts.sources.common import EmptySchedule
from scripts.sources.official import OFFICIAL_SOURCES, fetch_official_events, parse_official_schedule
from scripts.summarize_discovery import alerts
from scripts.validate import validate_staged_events

SPECS = {s.name: s for s in OFFICIAL_SOURCES}
TODAY = date(2026, 12, 18)


def test_golden_boy_banner_and_split_names_do_not_mix_dates():
    html = """
    <section><h2 class="display-4">Jan. 23: Barboza vs. Duarte</h2>
    <a href="/the-event/barboza-vs-duarte/#bouts">View bouts</a></section>
    <div class="h-100 px-4 pt-4">VS<h2>Ryan</h2><h2>Garcia</h2>
    <h2>Teofimo</h2><h2>Lopez</h2><p>February 6, 2027 | Las Vegas</p>
    <a href="https://tickets.example.org">Tickets</a></div>
    <div class="h-100 px-4 pt-4">VS<h2>A</h2><h2>B</h2></div>
    """
    spec = SPECS["Golden Boy"]
    cards = parse_official_schedule(html, spec, TODAY)
    assert [(c.title, c.event_date, c.source_url) for c in cards] == [
        ("Barboza vs Duarte", date(2027, 1, 23), "https://www.goldenboy.com/the-event/barboza-vs-duarte/"),
        ("Ryan Garcia vs Teofimo Lopez", date(2027, 2, 6), spec.url + "#2027-02-06-ryan-garcia-vs-teofimo-lopez"),
    ]
    assert update_existing({}, cards[1], "now") == []


@pytest.mark.parametrize("suffix,path", [
    (" Final Press Conference", "/news/fury"),
    ("", "/video/162547"), (" Weigh-In", "/news/live"),
    (" Interview", "/news/live"), ("", "/news/press-conference"),
])
def test_promotional_material_never_stages(suffix, path):
    title = "Fury vs Joshua" + suffix
    html = f'<article>January 1, 2027<a href="{path}">{title}</a></article>'
    assert not parse_official_schedule(html, SPECS["Zuffa Boxing"], TODAY)
    proposal = dict(title=title, source="https://www.ufc.com" + path,
                    score=0.1, card_role="main_event", date="2027-01-01")
    assert validate_staged_events([], [proposal])


@patch("scripts.sources.official.http.get")
def test_boxxer_explicit_empty_does_not_delete_future_queue(get):
    spec = SPECS["BOXXER"]
    get.side_effect = [Mock(status_code=200, text='<a href="/buy-tickets/">Upcoming</a>'),
                       Mock(status_code=200, text="MORE EVENT ANNOUNCEMENTS COMING SOON")]
    with pytest.raises(EmptySchedule):
        fetch_official_events(spec, TODAY)
    proposal = dict(title="Fox vs George", source=spec.url + "events/test", date="2027-01-01")
    status = dict(url=spec.url, status="skipped", health="empty")
    assert merge_staged_events([proposal], [], [status], TODAY) == [proposal]
    update_source_health([status], {spec.url: {"consecutive_failures": 9}}, "now")
    assert status["consecutive_failures"] == 0


def test_alert_after_three_failures_and_long_gap():
    state = {}
    for count in range(1, 5):
        status = dict(url="example", source="Example", status="skipped", health="blocked")
        state = update_source_health([status], state, "now")
        assert bool(alerts({"sources": [status]})) == (count >= 3)
    assert alerts({"sources": [], "gap_hours": 14})
