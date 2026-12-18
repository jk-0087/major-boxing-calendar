import json
from copy import deepcopy
from datetime import datetime, timezone

import pytest

from scripts.enrich import merge_bouts, propose
from scripts import verify_cards
from scripts.verify_cards import apply_updates, review

NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)
PAGE = """
<main><div><h1>Paul vs Doumbé</h1>
<p data-et-time="1798138800">December 24, 2026 at 2:00 PM</p>
<p>Coca-Cola Arena - Dubai, UAE</p></div>
<div><div><h2>Main Card</h2>
<p>Starting at <span class="et-time" data-et-time="1798138800">2:00 PM</span></p></div>
<div><div>Jake<h4>Paul</h4></div>VS<div>Cédric<h4>Doumbé</h4></div></div>
<div><div>Alistair<h4>Overeem</h4></div>VS<div>Errol<h4>Zimmerman</h4></div></div>
<div><div>Tammara<h4>Thibeault</h4></div>VS<div>Melinda<h4>Watpool</h4></div></div>
</div>
<div><h2>Prelims</h2><div>Wrong<h4>Fighter</h4></div></div>
<script>window.broadcastData = { main: { broadcasts:
[{"countries":["US"],"title":"ESPN"},{"countries":["AU"],"title":"Foxtel","secondTitle":"DAZN"}]
}, prelims: {broadcasts: []} };</script></main>
"""


def card():
    return dict(
        uid="test@example.com", sequence=1, status="Official", title="Jake Paul vs Cédric Doumbé",
        fighters={"red": "Jake Paul", "blue": "Cédric Doumbé"},
        venue=dict(name="TBA", city="Dubai", country="UAE", timezone="Asia/Dubai"),
        main_card=["Jake Paul vs Cédric Doumbé", "Alistair Overeem vs Opponent TBA"],
        sources=[dict(publisher="MVP", url="https://www.mostvaluablepromotions.com/event/paul-vs-doumbe/",
                      checked_at="2026-12-01T12:00:00+00:00")],
        promotion=["MVP"], titles=["Non-title"], broadcast={"australia": "TBA"},
        main_card_start=dict(value="2026-12-24T18:00:00+04:00", confidence="estimated"),
        end=dict(value="2026-12-24T23:00:00+04:00", confidence="estimated"),
        ring_walk=dict(value=None, confidence="tba"),
        history=[dict(date="2026-12-01", version=1, changes=["Approved"])],
    )


def test_verified_update_one_revision_and_no_churn():
    event = card()
    before = deepcopy(event)
    _, rows = review([event], {}, NOW, lambda _: PAGE)
    assert event == before
    updated, = apply_updates([event], [], rows, NOW)
    assert updated["main_card_start"] == dict(value="2026-12-24T23:00:00+04:00", confidence="confirmed")
    assert updated["end"]["value"] == "2026-12-25T04:00:00+04:00"
    assert updated["venue"]["name"] == "Coca-Cola Arena"
    assert updated["broadcast"]["australia"] == "Foxtel / DAZN"
    assert updated["main_card"] == [event["title"], "Alistair Overeem vs Errol Zimmerman",
                                    "Tammara Thibeault vs Melinda Watpool"]
    assert updated["uid"] == event["uid"] and updated["sequence"] == len(updated["history"]) == 2
    assert propose(PAGE, updated, NOW) == {}


def test_cli_preview_and_apply(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    events = data / "events.json"
    events.write_text(json.dumps([card()]))
    staged = data / "proposed-events.json"
    staged.write_text("[]")
    monkeypatch.setattr(verify_cards, "current_time", lambda: NOW)
    monkeypatch.setattr(verify_cards, "review",
                        lambda events, old, now: review(events, old, now, lambda _: PAGE))
    for mode in ("preview", "apply"):
        scratch = tmp_path / mode
        scratch.mkdir()
        args = ["verify_cards", str(scratch)] + (["--apply"] if mode == "apply" else [])
        monkeypatch.setattr("sys.argv", args)
        verify_cards.main()
        if mode == "preview":
            assert json.loads(events.read_text()) == [card()]
            assert not (tmp_path / "index.html").exists()
    assert json.loads(events.read_text())[0]["sequence"] == 2
    assert "DTSTART:20261224T190000Z" in (tmp_path / "major-boxing-calendar.ics").read_text()
    assert "Coca-Cola Arena" in (tmp_path / "index.html").read_text()
    assert staged.read_text() == "[]"


@pytest.mark.parametrize("old,new", [
    ("December 24", "December 25"), ("Cédric", "Another"), ("2:00 PM</span>", "3:00 PM</span>"),
    ("<main>", "<main>Cancelled"), ("<main>", "<main>Postponed"),
    ("<main>", "<main>New opponent"), ("1798138800", "1798225200"),
])
def test_conflicting_evidence_is_review_only(old, new):
    _, rows = review([card()], {}, NOW, lambda _: PAGE.replace(old, new))
    assert not rows[0].get("proposed")
    assert apply_updates([card()], [], rows, NOW) == [card()]


def test_confirmed_time_and_sydney_day_never_move():
    event = card()
    event["main_card_start"]["confidence"] = "confirmed"
    with pytest.raises(ValueError, match="Confirmed"):
        propose(PAGE, event, NOW)
    event["main_card_start"] = dict(value="2026-12-24T14:00:00+04:00", confidence="estimated")
    with pytest.raises(ValueError, match="date"):
        propose(PAGE, event, NOW)


def test_no_inference_from_other_markets_or_event_time():
    html = PAGE.replace('"AU"', '"REST"').replace('class="et-time"', 'class="door-time"')
    event = card()
    event["venue"]["city"] = "London"
    assert set(propose(html, event, NOW)) == {"main_card"}
    event["sources"][0]["url"] = "https://www.ringmagazine.com/event/test/"
    assert propose(PAGE, event, NOW) == {}


def test_known_fields_and_replacements_protected():
    event = card()
    event["broadcast"]["australia"] = "Kayo"
    event["venue"]["name"] = "Venue"
    assert set(propose(PAGE, event, NOW)) == {"main_card", "main_card_start", "end"}
    with pytest.raises(ValueError, match="replacement"):
        merge_bouts(["First Boxer vs Second Boxer"], [("First Boxer", "New Boxer")])


def test_matchroom_card_rows_only():
    event = card()
    event["sources"][0]["url"] = "https://www.matchroomboxing.com/events/example/"
    html = """<section class="single-event-hero"><div class="event-details">
      <p class="date">Thursday 24 December 2026</p>
      <div class="boxer-1"><h2>Jake Paul VS</h2></div>
      <div class="boxer-2"><h2>Cédric Doumbé</h2></div></div></section>
      <section class="undercard"><div class="fight">
      <div class="boxer-1"><h2>Alistair Overeem</h2></div>
      <div class="boxer-2"><h2>Errol Zimmerman</h2></div></div></section>
      <section>Other Boxer vs Another Opponent</section>"""
    assert propose(html, event, NOW) == {"main_card": [event["title"], "Alistair Overeem vs Errol Zimmerman"]}


def test_queensberry_date_guard_and_record_exclusion():
    event = card()
    event["sources"][0]["url"] = "https://queensberry.co.uk/pages/example"
    html = """<div class="banner-fight-events"><h6>24 | 12 | 26</h6></div>
    <div class="fighter-result-info-flex"><h3><span>Weight</span>Jake Paul</h3><h3>Cédric Doumbé</h3></div>
    <div class="featuring-fighter-name"><span>Alistair Overeem<p>12-1</p></span><span>Errol Zimmerman</span></div>"""
    assert propose(html, event, NOW)["main_card"][-1] == "Alistair Overeem vs Errol Zimmerman"
    with pytest.raises(ValueError, match="date"):
        propose(html.replace("24 |", "25 |"), event, NOW)
