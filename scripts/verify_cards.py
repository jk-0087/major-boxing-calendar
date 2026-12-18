"""Preview approved card updates, or apply verified gaps with --apply."""
from __future__ import annotations

import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from scripts.enrich import propose
from scripts.generate import current_time, parse_dt, render
from scripts.maintain import prepare_change
from scripts.sources import http

# Only approved primary pages on known hosts. Never follow scraped links.
HOSTS = {
    "matchroomboxing.com", "mostvaluablepromotions.com", "queensberry.co.uk",
    "toprank.com", "goldenboy.com", "shop.primetimeboxing.dk", "newsroom.mgmresorts.com",
    "wbcboxing.com", "premierboxingchampions.com", "boxxer.com", "nolimitboxing.com.au",
    "ufc.com", "ringmagazine.com",
}
PATTERNS = {
    "status": r"\b(?:cancel(?:l?ed|lation)|postpon\w*|reschedul\w*|called off|withdraw\w*|pulled out|moved to)\b",
    "timing": r"\b(?:main card|broadcast starts?|ring ?walks?|\d{1,2}:\d{2}|kl\. \d{1,2}\.\d{2}|\d{1,2}\s*[ap]\.?m)\b",
    "broadcast": r"\b(?:DAZN|Netflix|Kayo|Foxtel|Main Event|PPV|Paramount|Prime Video|Stan Sport|Fox Sports)\b",
    "venue": r"\b(?:venue|arena|stadium|centre|center|garden|hall|dome|kokugikan|the O2)\b",
    "titles": r"\b(?:WBA|WBC|WBO|IBF|world title|undisputed|interim|unification)\b",
    "bouts": r"\b(?:vs?|versus|undercard|co-main|faces|takes on)\b",
}


def extract(html, event):
    soup = BeautifulSoup(html, "html.parser")
    for node in soup.select("nav,footer,aside,script,style,noscript"):
        node.decompose()
    names = [re.sub(r" (Jr\.?|III|II)$", "", event["fighters"][side]).split()[-1]
             for side in ("red", "blue")]
    for root in (soup.find("main"), soup.find("article"), soup):
        if root:
            text = " ".join(root.stripped_strings).casefold()
            if all(re.search(rf"(?<!\w){re.escape(name.casefold())}(?!\w)", text) for name in names):
                break
    else:
        raise ValueError("Could not verify both fighters on the primary page")
    # Keep bounded text fragments as evidence, never treat a time as a confirmed start.
    lines = [line.strip() for line in re.split(r"\n+|(?<=[!?\.])\s+", root.get_text("\n", strip=True))]
    signals = {}
    for key, pattern in PATTERNS.items():
        hits = []
        for i, line in enumerate(lines):
            if re.search(r"\b(?:cookies?|consent|privacy policy)\b", line, re.I):
                continue
            if key == "status" and re.search(r"\b(?:last year|previously|in early 20\d\d)\b", line, re.I):
                continue
            match = re.search(pattern, line, re.I)
            if not match:
                continue
            if key == "bouts" and line.lower().rstrip(".") in {"v", "vs", "versus"}:
                context = [p for p in lines[max(0, i-9):i+10]
                           if not re.fullmatch(r"[WLD]|[0-9 -]+", p)]
                line = " ".join(context)
            elif len(line) < 24:
                line = " ".join(lines[max(0, i-1):i+2])
            else:
                line = line[max(0, match.start()-75):]
            snippet = " ".join(line.split())[:200]
            if snippet not in hits:
                hits.append(snippet)
        if hits:
            signals[key] = hits[:20]
    if not signals:
        raise ValueError("No usable event details")
    return signals


def fetch(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc.lower().removeprefix("www.") not in HOSTS:
        raise ValueError("Primary source requires manual review")
    response = http.get(url, allow_redirects=False, timeout=(5, 12))
    if response.status_code != 200:
        raise ValueError(f"HTTP {response.status_code}")
    return response.text


def review(events, previous, now, read=fetch):
    def check(event):
        uid = event["uid"]
        url = event["sources"][0]["url"]
        start = parse_dt(event["main_card_start"]["value"])
        near = start - now <= timedelta(days=7)
        old = previous.get(uid, {})
        if old.get("url") != url or old.get("sequence") != event["sequence"]:
            old = {}
        if old:
            checked = parse_dt(old["checked_at"]).astimezone(now.tzinfo)
            age = (now.date() - checked.date()).days
            if 0 <= age < (1 if near else 7) and (not near or old.get("near")):
                return old, None
        row = {"title": event["title"], "url": url, "uid": uid,
               "current": {k: event[k] for k in ("main_card_start", "venue", "broadcast", "titles", "main_card")}}
        try:
            html = read(url)
            signals = extract(html, event)
        except (requests.RequestException, ValueError) as exc:
            return old, dict(row, error=str(exc)[:200])
        baseline = old.get("signals", {})
        diff = {key: {"added": [v for v in signals.get(key, []) if v not in baseline.get(key, [])],
                      "removed": [v for v in baseline.get(key, []) if v not in signals.get(key, [])]}
                for key in PATTERNS if signals.get(key) != baseline.get(key)}
        snapshot = {"sequence": event["sequence"], "url": url, "near": near,
                    "checked_at": now.isoformat(), "signals": signals}
        row.update(baseline=not old, changes=diff, status_warning=bool(signals.get("status")))
        if not row["status_warning"]:
            try:
                row["proposed"] = propose(html, event, now)
            except ValueError as exc:
                row["manual"] = str(exc)
        return snapshot, row

    pending = [e for e in events if e["status"] != "Cancelled" and parse_dt(e["end"]["value"]) > now]
    state, rows = {}, []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for event, (snapshot, row) in zip(pending, pool.map(check, pending)):
            if snapshot:
                state[event["uid"]] = snapshot
            if row:
                rows.append(row)
    return state, rows


def apply_updates(events, staged, rows, now):
    for row in rows:
        patch = row.get("proposed")
        if not patch:
            continue
        events, _ = prepare_change(
            events, staged, "update", row["uid"], patch,
            "Verified promoter update: " + ", ".join(sorted(patch)), now,
        )
    return events


def main():
    from zoneinfo import ZoneInfo
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    cache = args.directory / "approved-snapshots.json"
    previous = json.loads(cache.read_text()) if cache.exists() else {}
    events = json.loads(Path("data/events.json").read_text())
    now = current_time().astimezone(ZoneInfo("Australia/Sydney"))
    state, rows = review(events, previous, now)
    pending = [row for row in rows if row.get("proposed")]
    if args.apply and pending:
        staged = json.loads(Path("data/proposed-events.json").read_text())
        updated = apply_updates(events, staged, rows, now)
        calendar, website = render(updated, now)
        Path("data/events.json").write_text(json.dumps(updated, indent=2, ensure_ascii=False) + "\n")
        Path("major-boxing-calendar.ics").write_bytes(calendar.encode("utf-8"))
        Path("index.html").write_text(website)
        for row in pending:
            state[row["uid"]]["sequence"] += 1
    print("## Approved card review\n")
    mode = "applied" if args.apply else "proposed"
    print(f"{len(rows)} cards checked. Updates {mode}: {len(pending)}. See review artifact for details.\n")
    for row in rows:
        if "error" in row:
            label = "manual check required"
        elif row["baseline"]:
            label = "baseline captured"
        else:
            label = ", ".join(row["changes"]) or "unchanged"
        if row.get("status_warning"):
            label = "possible cancellation or schedule change — check source; " + label
        if row.get("manual"):
            label += "; check manually: " + row["manual"]
        if row.get("proposed"):
            label += f"; {mode}: " + ", ".join(row["proposed"])
        print(f"- {row['title']}: {label}")
        if row.get("error") or row.get("manual") or row.get("status_warning") or (not row.get("baseline") and row.get("changes")):
            print(f"::warning title=Review approved card::{row['title']} — {label}", file=sys.stderr)
    cache.write_text(json.dumps(state, ensure_ascii=False))
    cache.with_name("card-review.json").write_text(json.dumps(
        {"checked_at": now.isoformat(), "mode": mode, "cards": rows}, indent=2, ensure_ascii=False
    ))


if __name__ == "__main__":
    main()
