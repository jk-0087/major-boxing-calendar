from __future__ import annotations
from dataclasses import dataclass
from datetime import date
import re
from urllib.parse import unquote, urlsplit


def is_promotional(title: str, url: str) -> bool:
    path = unquote(urlsplit(url).path)
    return bool(re.search(
        r"\b(?:press[- ]+conference|weigh[- ]?ins?|interviews?|videos?|highlights?|"
        r"face[- ]?offs?|open[- ]workouts?|media[- ]day|press[- ]tour|trailers?)\b",
        f"{title} {path}", re.I,
    ))


@dataclass(frozen=True)
class DiscoveredEvent:
    title: str
    event_date: date
    source_url: str
    card_role: str

    @property
    def fighters(self) -> tuple[str, str]:
        left, right = self.title.split(" vs ", 1)
        return left.strip(), right.strip()
