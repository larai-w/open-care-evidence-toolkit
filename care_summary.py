#!/usr/bin/env python3
"""Check whether a written summary states the days that have no record.

Offline and rule based. It looks at how a summary talks about gaps; it does not
judge whether the rest of the summary is true.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

from care_evidence import STATUSES, valid_timestamp

RULES = {
    "unstated_gap": {
        "en": "A day without a record is not stated in the summary",
        "ja": "記録のない日が、まとめに書かれていません",
    },
    "gap_as_absence": {
        "en": "A day without a record is described as if nothing happened",
        "ja": "記録のない日が、「何もなかった」ように書かれています",
    },
    "whole_period_claim": {
        "en": "The summary speaks for every day although some days have no record",
        "ja": "記録のない日があるのに、期間の全部の日について書かれています",
    },
}

MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
MONTH = "|".join(f"{name}|{name[:3]}" for name in MONTHS)
TO = r"\s*(?:-|–|〜|~|to|through|から)\s*"
AND = r"(?:\s*(?:,|、|and|&|と|・)\s*)+"
# A number followed by a unit is an amount, not a day: "January 9, 5 minutes"
DAY = r"[0-9]{1,2}(?![0-9]|\s*-?(?:min|hour|time|step|%|分|時|回|歩))"

# Each pattern yields a month and a list of days or day ranges, such as "10, 12-14".
DATES = [
    re.compile(r"(?<![0-9])[0-9]{4}-(?P<month>[0-9]{2})-(?P<days>[0-9]{2})(?![0-9])"),
    re.compile(rf"(?P<month>[0-9]{{1,2}})月\s*(?P<days>(?:{DAY}{TO})?{DAY}日(?:(?:{TO}|{AND})(?:{DAY}{TO})?{DAY}日)*)"),
    re.compile(rf"\b(?P<month>{MONTH})\.?\s+(?P<days>{DAY}(?:(?:{TO}|{AND}){DAY})*)", re.IGNORECASE),
    re.compile(rf"\b(?P<days>{DAY}(?:(?:{TO}|{AND}){DAY})*)\s+(?P<month>{MONTH})\b", re.IGNORECASE),
    re.compile(rf"(?<![0-9/])(?P<month>[0-9]{{1,2}})/(?P<days>{DAY}(?:{TO}{DAY}(?!/))?)(?!/)"),
]
GAP = re.compile(
    r"\bno (?:records?|entry|entries|data)\b|\bnot recorded\b|\bunrecorded\b|\bmissing\b|\b(?:record|entry) is missing\b"
    r"|記録(?:が|は|も)?(?:な[いくし]|ありません|無[いくし]|抜けて)|未記録|記入(?:が|は)?(?:な[いくし]|ありません)",
    re.IGNORECASE,
)
ABSENCE = re.compile(
    r"\bno (?:problems?|issues?|incidents?|changes?|concerns?)\b|\bnothing happened\b|\bas usual\b|\b(?:was|were) fine\b"
    r"|(?:問題|異常|変わり|変化)(?:が|は|も)?(?:な[いくし]|ありません)|何も(?:なかった|ありません|起き)|いつも(?:通|どお)り",
    re.IGNORECASE,
)
# The phrase goes with the date after it: "no record on", "no problems from"
BEFORE_DATE = re.compile(r"^[a-z ]{1,30}\b(?:on|for|from|between)\s+$", re.IGNORECASE)
WHOLE_PERIOD = re.compile(r"\b(?:every|each) (?:single )?day\b|\ball (?:week|days)\b|\bthroughout the (?:week|period)\b|毎日|週間ずっと|期間中ずっと", re.IGNORECASE)
SENTENCE_END = re.compile(r"(?<=[。！？!?\n])|(?<=[a-z0-9]{2}\.)\s+(?=[A-Z]|[0-9]{1,2} (?:" + MONTH.title() + "))")


def load_events(path: Path) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    events = payload.get("events") if isinstance(payload, dict) else payload
    if not isinstance(events, list) or any(not isinstance(event, dict) for event in events):
        raise ValueError("JSON must contain an event array or an events array wrapper")
    return events


def period_days(start: date, end: date) -> list[date]:
    if end < start:
        raise ValueError("The period ends before it starts")
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


def recorded_days(events: list[dict]) -> set[date]:
    """Days with at least one record. A not_recorded event does not count as one."""
    days = set()
    for event in events:
        if not valid_timestamp(event.get("observed_at")):
            raise ValueError(f"Event {event.get('event_id')!r} needs a valid observed_at")
        if not isinstance(event.get("status"), str) or event["status"] not in STATUSES:
            raise ValueError(f"Event {event.get('event_id')!r} needs a valid status")
        if event["status"] != "not_recorded":
            # The calendar day where the observation was made, as written with its own offset
            days.add(date.fromisoformat(event["observed_at"][:10]))
    return days


def month_number(text: str) -> int:
    if text.isdigit():
        return int(text)
    return next(index for index, name in enumerate(MONTHS, 1) if name.startswith(text.lower()))


def find_dates(sentence: str, days: list[date]) -> list[tuple[int, set[date]]]:
    """Positions of the dates in a sentence, matched to the days of the period."""
    found, used = [], []
    for pattern in DATES:
        for match in pattern.finditer(sentence):
            if any(match.start() < end and start < match.end() for start, end in used):
                continue
            used.append(match.span())
            month, wanted = month_number(match["month"]), set()
            for part in re.split(AND, match["days"]):
                numbers = [int(number) for number in re.findall(r"[0-9]+", part)]
                if numbers:
                    wanted.update(range(numbers[0], numbers[-1] + 1))
            found.append((match.start(), {day for day in days if day.month == month and day.day in wanted}))
    return found


def described_days(text: str, days: list[date]) -> dict[str, dict[date, str]]:
    """Which days the summary calls a gap, and which it says were uneventful."""
    result: dict[str, dict[date, str]] = {"gap": {}, "absence": {}}
    for sentence in filter(None, (part.strip() for part in SENTENCE_END.split(text))):
        tokens = [(position, "date", found) for position, found in find_dates(sentence, days)]
        tokens += [(match.start(), "gap", None) for match in GAP.finditer(sentence)]
        tokens += [(match.start(), "absence", None) for match in ABSENCE.finditer(sentence)]
        starts = {position for position, _ in find_dates(sentence, days)}
        active: set[date] = set()
        waiting = None  # A phrase written before its date: "no record on 7 January"
        phrase_seen = False
        for position, kind, found in sorted(tokens, key=lambda token: token[0]):
            if kind == "date":
                active = found if phrase_seen else active | found
                phrase_seen = False
                if waiting:
                    result[waiting].update(dict.fromkeys(found, sentence))
            elif any(position < start and BEFORE_DATE.search(sentence[position:start]) for start in starts):
                active, waiting = set(), kind
            elif active:
                result[kind].update(dict.fromkeys(active, sentence))
                phrase_seen, waiting = True, None
            else:
                waiting = kind
    return result


def check_summary(events: list[dict], text: str, start: date, end: date, lang: str = "en") -> dict:
    if not text.strip():
        raise ValueError("The summary is empty")
    days = period_days(start, end)
    gaps = [day for day in days if day not in recorded_days(events)]
    described = described_days(text, days)
    issues = []

    def add(rule: str, day: date | None, sentence: str | None) -> None:
        issues.append({"rule": rule, "date": day.isoformat() if day else None, "message": RULES[rule][lang], "sentence": sentence})

    for day in gaps:
        if day in described["absence"]:
            add("gap_as_absence", day, described["absence"][day])
        elif day not in described["gap"]:
            add("unstated_gap", day, None)
    if gaps:
        for sentence in filter(None, (part.strip() for part in SENTENCE_END.split(text))):
            if WHOLE_PERIOD.search(sentence):
                add("whole_period_claim", None, sentence)
    return {
        "tool": "open-care-evidence-toolkit-summary",
        "period": {"from": start.isoformat(), "to": end.isoformat()},
        "days": len(days),
        "days_without_record": [day.isoformat() for day in gaps],
        "issues": len(issues),
        "results": issues,
    }


def render(report: dict, fmt: str, lang: str = "en") -> str:
    if fmt == "json":
        return json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    gaps = ", ".join(report["days_without_record"])
    if lang == "ja":
        lines = ["# まとめの抜けチェック\n", f"- 期間: {report['period']['from']} 〜 {report['period']['to']}（{report['days']}日）", f"- 記録のない日: {gaps or 'なし'}", f"- 問題数: {report['issues']}", ""]
    else:
        lines = ["# Summary gap check\n", f"- Period: {report['period']['from']} to {report['period']['to']} ({report['days']} days)", f"- Days without a record: {gaps or 'none'}", f"- Issues: {report['issues']}", ""]
    for issue in report["results"]:
        where = f"{issue['date']}: " if issue["date"] else ""
        lines.append(f"- ⚠️ {where}{issue['message']}")
        if issue["sentence"]:
            lines.append(f"  > {issue['sentence']}")
    return "\n".join(lines).rstrip("\n") + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Check whether a summary states the days that have no record")
    parser.add_argument("events", type=Path, help="JSON events")
    parser.add_argument("summary", type=Path, help="plain text summary")
    parser.add_argument("--from", dest="start", type=date.fromisoformat, required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--to", dest="end", type=date.fromisoformat, required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--lang", choices=("en", "ja"), default="en", help="diagnostic language (default: en)")
    parser.add_argument("--fail-on-issues", action="store_true", help="exit with status 1 when issues are found")
    args = parser.parse_args()
    try:
        report = check_summary(load_events(args.events), args.summary.read_text(encoding="utf-8-sig"), args.start, args.end, args.lang)
    except (OSError, ValueError) as error:
        label = "入力エラー" if args.lang == "ja" else "Input error"
        print(f"{label}: {error}", file=sys.stderr)
        return 2
    print(render(report, args.format, args.lang), end="")
    return 1 if args.fail_on_issues and report["issues"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
