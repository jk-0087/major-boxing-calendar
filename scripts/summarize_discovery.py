#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def alerts(report: dict) -> list[str]:
    warnings = [
        f"{s['source']}: {s['health']} for {s['consecutive_failures']} consecutive checks"
        for s in report["sources"] if s.get("alert")
    ]
    if "gap_hours" in report:
        warnings.append(f"Discovery gap: {report['gap_hours']} hours since previous check")
    return warnings


def render_summary(report: dict) -> str:
    lines = [
        "## Boxing source health",
        "",
        f"Checked: `{report['checked_at']}`",
        "",
        "| Source | Status | Events | Seconds | Failure streak | Last success | Detail |",
        "| --- | --- | ---: | ---: | ---: | --- | --- |",
    ]
    for source in report["sources"]:
        detail = str(
            source.get("error", source.get("proposal_policy", source.get("detail", "")))
        ).replace("\n", "<br>").replace("|", "\\|")
        lines.append(
            f"| {source['source']} | {source.get('health', source['status'])} | "
            f"{source.get('events', '—')} | {source.get('duration_seconds', '—')} | "
            f"{source.get('consecutive_failures', '—')} | {source.get('last_success_at') or '—'} | {detail} |"
        )
    lines.extend(
        [
            "",
            f"Matched changes: **{len(report['changes'])}**  ",
            f"New unmatched this run: **{len(report['current_unmatched'])}**  ",
            f"Total staged after safe merge: **{len(report['staged'])}**",
        ]
    )
    if alerts(report):
        lines.extend(["", "### Needs attention", *["- " + text for text in alerts(report)]])
    return "\n".join(lines)


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: summarize_discovery.py REPORT.json")
    path = Path(sys.argv[1])
    if not path.exists():
        print("## Boxing source health\n\nDiscovery report was not produced.")
        return 0
    report = json.loads(path.read_text(encoding="utf-8"))
    if os.getenv("GITHUB_ACTIONS"):
        for message in alerts(report):
            print(f"::warning title=Calendar discovery::{message}", file=sys.stderr)
    print(render_summary(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
