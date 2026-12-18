"""Golden Boy's featured banner and split-heading upcoming cards."""
from __future__ import annotations

import re
from datetime import date
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from scripts.models import DiscoveredEvent
from scripts.sources.common import (
    FIGHT_RE, SourceSpec, _clean_fighter, _parse_date, looks_like_fight,
)


def parse_goldenboy_schedule(soup: BeautifulSoup, spec: SourceSpec, today: date) -> list[DiscoveredEvent]:
    found = {}

    def add(card, label, left, right):
        when = _parse_date(re.sub(r"\.(?=\s+\d)", "", label), today)
        left, right = _clean_fighter(left), _clean_fighter(right)
        if not when or when < today or not looks_like_fight(left, right):
            return
        urls = set()
        for link in card.select('a[href*="/the-event/"]'):
            url = urlsplit(urljoin(spec.url, link["href"]))
            if url.scheme == "https" and url.hostname in {"goldenboy.com", "www.goldenboy.com"}:
                urls.add(url._replace(fragment="", query="").geturl())
        if len(urls) > 1:
            return
        # Never promote a ticket vendor or TV subscription link to a source.
        # Shared listing pages need distinct selectors for staging and approval.
        slug = re.sub("[^a-z0-9]+", "-", f"{left} vs {right}".casefold()).strip("-")
        source = next(iter(urls), f"{spec.url}#{when}-{slug}")
        found[(when, source, left, right)] = DiscoveredEvent(
            f"{left} vs {right}", when, source, "main_event"
        )

    for heading in soup.select("h2.display-4"):
        label, _, title = heading.get_text(" ", strip=True).partition(":")
        fight = FIGHT_RE.fullmatch(title.strip())
        if fight:
            add(heading.parent, label, fight["a"], fight["b"])
    for card in soup.select(".h-100.px-4.pt-4"):
        parts = [h.get_text(" ", strip=True) for h in card.select("h2")]
        if len(parts) != 4 or not all(parts) or not card.find(string=re.compile(r"^\s*VS\.?\s*$", re.I)):
            continue
        add(card, card.get_text(" ", strip=True), " ".join(parts[:2]), " ".join(parts[2:]))
    return sorted(found.values(), key=lambda item: (item.event_date, item.title))
