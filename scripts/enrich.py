"""Read only event-scoped promoter fields. Never infer details from article text."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from scripts.generate import SYDNEY, parse_dt
from scripts.models import is_promotional
from scripts.sources.common import _parse_date, looks_like_fight
from scripts.sources.mvp import _mvp_date


@dataclass
class Listing:
    day: date
    headline: tuple[str, str]
    bouts: list[tuple[str, str]]
    start: datetime | None = None
    broadcaster: str | None = None
    venue: str | None = None


def one(root, selector):
    nodes = root.select(selector)
    if len(nodes) != 1:
        raise ValueError(f"Expected one {selector} on the event page")
    return nodes[0]


def text(node):
    return " ".join(node.stripped_strings)


def pair(nodes):
    if len(nodes) != 2:
        raise ValueError("Ambiguous fighter pairing")
    return tuple(text(n) for n in nodes)


def matchroom(soup, event):
    hero = one(soup, ".single-event-hero .event-details")
    day = datetime.strptime(text(one(hero, ".date")), "%A %d %B %Y").date()

    def fighters(block):
        left = text(one(block, ".boxer-1 h2"))
        right = text(one(block, ".boxer-2 h2"))
        return re.sub(r"\s+VS\.?$", "", left, flags=re.I), right

    bouts = [fighters(row) for row in soup.select("section.undercard .fight")]
    return Listing(day, fighters(hero), bouts)


def queensberry(soup, event):
    banner = one(soup, ".banner-fight-events")
    dates = [text(n) for n in banner.select("h6") if "|" in text(n)]
    if len(dates) != 1 or not re.fullmatch(r"\d{1,2}\s*\|\s*\d{1,2}\s*\|\s*(?:\d{2}|\d{4})", dates[0]):
        raise ValueError("Missing or ambiguous Queensberry date")
    day = _parse_date(dates[0], parse_dt(event["main_card_start"]["value"]).date())
    for division in soup.select(".fighter-result-info-flex h3 > span"):
        division.decompose()
    headline = pair(soup.select(".fighter-result-info-flex h3"))
    bouts = []
    for row in soup.select(".featuring-fighter-name"):
        for record in row.select("p"):
            record.decompose()
        bouts.append(pair(row.find_all("span", recursive=False)))
    return Listing(day, headline, bouts)


def australian_broadcast(soup):
    # Decode just the main-card JSON array; never execute embedded Javascript.
    arrays = [m.string[m.end():] for script in soup.find_all("script")
              for m in re.finditer(r"\bbroadcastData\s*=\s*\{\s*main:\s*\{\s*broadcasts:\s*", script.get_text())]
    if len(arrays) != 1:
        return None
    entries, _ = json.JSONDecoder().raw_decode(arrays[0])
    if not isinstance(entries, list) or not all(isinstance(x, dict) for x in entries):
        raise ValueError("Invalid MVP broadcast data")
    au = [x for x in entries if isinstance(x.get("countries"), list) and "AU" in x["countries"]]
    if len(au) != 1:
        return None
    names = [au[0].get(k) for k in ("title", "secondTitle", "thirdTitle") if au[0].get(k)]
    known = ("DAZN", "DAZN PPV", "Foxtel", "Kayo Sports", "Main Event", "Netflix",
             "Prime Video", "ESPN", "Stan Sport", "Paramount+")
    if names and all(name in known for name in names):
        return " / ".join(names)
    return None


def mvp(soup, event):
    header = one(soup, "h1").parent
    info = header.find_all("p", recursive=False)
    if len(info) != 2:
        raise ValueError("Unrecognised MVP event header")
    day = _mvp_date(text(info[0]))
    headings = [h for h in soup.select("h2") if text(h).casefold() == "main card"]
    if len(headings) != 1:
        raise ValueError("No unique main card")
    heading = headings[0].parent
    fights = []
    for block in heading.find_next_siblings():
        if block.find("h2"):
            break
        names = block.select("h4")
        if names:
            fights.append(pair([n.parent for n in names]))
    if not fights:
        raise ValueError("Missing MVP headliner")
    listing = Listing(day, fights[0], fights[1:], broadcaster=australian_broadcast(soup))
    venue, _, location = text(info[1]).partition(" - ")
    city = event["venue"]["city"].split(",")[0]
    if city.casefold() not in {"", "tba", "tbd"} and location.split(",")[0].casefold() == city.casefold():
        listing.venue = venue

    clock = heading.select("span.et-time[data-et-time]")
    if clock:
        node = one(heading, "span.et-time[data-et-time]")
        stamp = node["data-et-time"]
        if not re.fullmatch(r"\d{10}", stamp) or stamp != info[0].get("data-et-time"):
            raise ValueError("Inconsistent MVP time fields")
        instant = datetime.fromtimestamp(int(stamp), timezone.utc)
        eastern = instant.astimezone(ZoneInfo("America/New_York"))
        label = eastern.strftime("%I:%M %p").lstrip("0")
        if (text(node) != label or text(node.parent) != "Starting at " + label
                or not text(info[0]).endswith(" at " + label)):
            raise ValueError("Main-card label doesn't match timestamp")
        listing.start = instant
    return listing


ADAPTERS = {
    "matchroomboxing.com": ("/events/", matchroom),
    "queensberry.co.uk": ("/pages/", queensberry),
    "mostvaluablepromotions.com": ("/event/", mvp),
}


def key(name):
    return re.sub(r"\W+", "", re.sub(r"\s+jn?r\.?$", "", name.casefold()))


def merge_bouts(card, bouts):
    result = list(card)
    seen = set()
    for left, right in bouts:
        if any(name.casefold() in {"", "tba", "tbd", "opponent tba"} for name in (left, right)):
            continue
        if (not looks_like_fight(left, right) or is_promotional(f"{left} vs {right}", "")
                or any(not re.fullmatch(r"[^\W\d_]+(?:[.'’ -][^\W\d_]+)*\.?", name)
                       or re.search(r"\b(?:opponent|pending|unknown|tba|tbd|vs|confirmed)\b", name, re.I)
                       or not 2 <= len(name.split()) <= 5 or len(name) > 65
                       for name in (left, right))):
            raise ValueError("Unrecognised supporting fighter")
        names = {key(left), key(right)}
        if len(names) != 2 or names & seen:
            raise ValueError("Repeated or conflicting supporting fighter")
        seen.update(names)
        add = f"{left} vs {right}"
        for i, existing in enumerate(result):
            fighters = existing.split(" vs ")
            if len(fighters) != 2:
                if existing != "Undercard TBA":
                    raise ValueError("Non-standard existing bout; check manually")
                continue
            old = {key(name) for name in fighters}
            if names == old:
                break
            if names & old:
                if i and any(name.casefold() in {"opponent tba", "tba", "tbd"} for name in fighters):
                    result[i] = add
                    break
                raise ValueError("Possible replacement opponent")
        else:
            result.append(add)
    if len(result) > len(card):
        result = [line for line in result if line != "Undercard TBA"]
    return result


def propose(html, event, now):
    url = urlsplit(event["sources"][0]["url"])
    adapter = ADAPTERS.get(url.netloc.lower().removeprefix("www."))
    if (not adapter or url.scheme != "https" or not url.path.startswith(adapter[0])
            or not url.path[len(adapter[0]):].strip("/") or event["status"] != "Official"):
        return {}
    start = parse_dt(event["main_card_start"]["value"])
    if start <= now or not event["venue"].get("timezone"):
        return {}
    zone = ZoneInfo(event["venue"]["timezone"])
    day = start.astimezone(zone).date()
    soup = BeautifulSoup(html, "html.parser")
    listing = adapter[1](soup, event)
    if listing.day != day:
        raise ValueError("Promoter date differs or is missing")
    if re.search(r"\b(?:cancel(?:l?ed|lation)|postpon\w*|reschedul\w*|called off|pulled out|"
                 r"withdraws?|withdrawn|replaced|replacement|new opponent|date change)\b", text(soup), re.I):
        raise ValueError("Possible status or opponent change")
    if {key(name) for name in listing.headline} != {key(event["fighters"][s]) for s in ("red", "blue")}:
        raise ValueError("Main event does not match approved fighters")

    patch = {}
    if listing.start and listing.start != start and event["main_card_start"]["confidence"] == "confirmed":
        raise ValueError("Confirmed time conflict")
    if listing.start and event["main_card_start"]["confidence"] == "estimated":
        new = listing.start
        if (new <= now or new.astimezone(zone).date() != day
                or new.astimezone(SYDNEY).date() != start.astimezone(SYDNEY).date()):
            raise ValueError("Broadcast start would change date or is already past")
        end = parse_dt(event["end"]["value"])
        if new != start and event["end"]["confidence"] == "estimated":
            end += new - start
            patch["end"] = {"value": end.astimezone(zone).isoformat()}
        walk = event["ring_walk"]["value"]
        if end <= new or (walk and not new <= parse_dt(walk) < end):
            raise ValueError("Broadcast conflicts with finish or ring walk")
        patch["main_card_start"] = {"value": new.astimezone(zone).isoformat(), "confidence": "confirmed"}

    if listing.broadcaster and event["broadcast"]["australia"].casefold() in {"tba", "tbd"}:
        patch["broadcast"] = {"australia": listing.broadcaster}
    if (listing.venue and event["venue"]["name"].casefold() in {"tba", "tbd"}
            and re.fullmatch(r"[\w .,'’&()-]{3,90}", listing.venue)
            and not re.search(r"\b(tba|tbd|unknown|pending|unconfirmed|announced|confirmed)\b", listing.venue, re.I)):
        patch["venue"] = {"name": listing.venue}
    bouts = merge_bouts(event["main_card"], listing.bouts)
    if bouts != event["main_card"]:
        patch["main_card"] = bouts
    return patch
