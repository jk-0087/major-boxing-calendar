"""ZUFFA schedule-specific parsing."""
from __future__ import annotations

import re
from datetime import date
from urllib.parse import unquote, urlsplit
from bs4 import BeautifulSoup
from bs4.element import Tag
from scripts.models import DiscoveredEvent
from scripts.sources.common import (
    SourceSpec, FIGHT_RE, _clean, _clean_fighter, _parse_date, looks_like_fight,
)


EDITORIAL = re.compile(
    r"\b(?:previews?|results?|scorecards?|highlights?|recaps?|replays?|retrospectives?"
    r"|reviews?|look[- ]back|throwbacks?|post[- ]fight)\b", re.I,
)


def is_editorial(url: str, text: str) -> bool:
    return bool(EDITORIAL.search(unquote(urlsplit(url).path)) or EDITORIAL.search(text))


def article_scope(anchor: Tag) -> Tag:
    """Stop at the individual story, never a carousel or shared news grid."""
    for parent in anchor.parents:
        classes = set(parent.get("class", []))
        if parent.name == "article" or classes & {"card__inner", "card", "splide__slide"}:
            return parent
        if classes & {"splide__list", "grid__content", "views-infinite-scroll-content-wrapper"}:
            break
    # Unknown layouts must supply both the date and matchup inside the link.
    return anchor


def parse_zuffa_headlines(
    soup: BeautifulSoup,
    spec: SourceSpec,
    today: date,
) -> list[DiscoveredEvent]:
    """Read official headline features even when their links only sell tickets."""
    found: dict[tuple[str, date], DiscoveredEvent] = {}
    for block in soup.select(".fifty-fifty__text-block"):
        heading = block.select_one(".fifty-fifty__title")
        body = block.select_one(".fifty-fifty__body")
        if heading is None or body is None:
            continue
        text = _clean(body.get_text(" ", strip=True))
        if is_editorial(spec.url, block.get_text(" ", strip=True)):
            continue
        if not re.search(r"\b(?:main[ -]event|headline\w*)\b", text, re.I):
            continue
        fight = FIGHT_RE.fullmatch(_clean(heading.get_text(" ", strip=True)))
        event_date = _parse_date(text, today)
        if fight is None or event_date is None or event_date < today:
            continue
        left, right = (_clean_fighter(fight.group(side)) for side in ("a", "b"))
        if not looks_like_fight(left, right):
            continue
        title = f"{left} vs {right}"
        # Keep the verifiable official source, not an external ticket shortlink.
        found[(title.casefold(), event_date)] = DiscoveredEvent(
            title, event_date, spec.url, card_role="main_event"
        )
    return sorted(found.values(), key=lambda event: (event.event_date, event.title))
