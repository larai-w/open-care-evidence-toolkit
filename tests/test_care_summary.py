import json
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path

from care_summary import check_summary, load_events

ROOT = Path(__file__).resolve().parents[1]
EVENTS = load_events(ROOT / "fixtures/summary-events.json")
START, END = date(2026, 1, 5), date(2026, 1, 10)


def findings(text, events=EVENTS, start=START, end=END):
    report = check_summary(events, text, start, end)
    return [(item["rule"], item["date"]) for item in report["results"]]


class SummaryGapTest(unittest.TestCase):
    def test_fixtures(self):
        for suffix in ("txt", "ja.txt"):
            with self.subTest(suffix=suffix):
                stated = (ROOT / f"fixtures/summary-stated.{suffix}").read_text(encoding="utf-8")
                hidden = (ROOT / f"fixtures/summary-hidden.{suffix}").read_text(encoding="utf-8")
                self.assertEqual(findings(stated), [])
                self.assertEqual(findings(hidden), [
                    ("gap_as_absence", "2026-01-07"),
                    ("unstated_gap", "2026-01-08"),
                    ("whole_period_claim", None),
                ])

    def test_days_without_record(self):
        # 7 January is an explicit not_recorded event, 8 January has no event, 9 January is not_occurring
        report = check_summary(EVENTS, "x", START, END)
        self.assertEqual(report["days_without_record"], ["2026-01-07", "2026-01-08"])

    def test_stated_gap_wordings(self):
        for text in (
            "No records on January 7 and 8.",
            "There is no record for 7-8 January.",
            "Jan. 7 to 8: not recorded.",
            "2026-01-07 and 2026-01-08 have no entries.",
            "1/7〜8は未記録です。",
            "1月7日、1月8日は記録がありません。",
            "1月7〜8日は記録なし。",
            "1月7日は記録がなく、1月8日も記録がありません。",
        ):
            with self.subTest(text=text):
                self.assertEqual(findings(text), [])

    def test_gap_explained_as_nothing_happened(self):
        for text in (
            "No record on 7 and 8 January, so there were no problems.",
            "1月7日と8日は記録がないので、問題ありませんでした。",
        ):
            with self.subTest(text=text):
                self.assertEqual(findings(text), [("gap_as_absence", "2026-01-07"), ("gap_as_absence", "2026-01-08")])

    def test_phrase_belongs_to_its_own_date(self):
        text = "1月7日と8日は記録がなく、1月10日は問題ありませんでした。"
        self.assertEqual(findings(text), [])
        text = "7 and 8 January have no record, and there were no problems on 10 January."
        self.assertEqual(findings(text), [])

    def test_amounts_and_other_months_are_not_days(self):
        self.assertEqual(findings("January 6, 8 minutes, no record on 7 January."), [("unstated_gap", "2026-01-08")])
        self.assertEqual(findings("No record on 7 and 8 February."), [("unstated_gap", "2026-01-07"), ("unstated_gap", "2026-01-08")])

    def test_every_day_claim_is_fine_without_gaps(self):
        self.assertEqual(findings("A walk every day.", end=date(2026, 1, 6)), [])

    def test_period_across_the_year_end(self):
        self.assertEqual(
            findings("No record from December 31 to 31 and on January 1.", events=[], start=date(2025, 12, 31), end=date(2026, 1, 1)),
            [],
        )

    def test_invalid_input(self):
        with self.assertRaises(ValueError):
            check_summary(EVENTS, " \n", START, END)
        with self.assertRaises(ValueError):
            check_summary(EVENTS, "x", END, START)
        with self.assertRaises(ValueError):
            check_summary([{**EVENTS[0], "observed_at": "2026-01-05"}], "x", START, END)
        with self.assertRaises(ValueError):
            check_summary([{**EVENTS[0], "status": "unknown"}], "x", START, END)


class SummaryCliTest(unittest.TestCase):
    def run_cli(self, summary, *extra):
        return subprocess.run(
            [sys.executable, str(ROOT / "care_summary.py"), str(ROOT / "fixtures/summary-events.json"), str(ROOT / "fixtures" / summary), "--from", "2026-01-05", "--to", "2026-01-10", *extra],
            capture_output=True, text=True, encoding="utf-8",
        )

    def test_exit_codes(self):
        self.assertEqual(self.run_cli("summary-stated.txt", "--fail-on-issues").returncode, 0)
        self.assertEqual(self.run_cli("summary-hidden.txt").returncode, 0)
        gated = self.run_cli("summary-hidden.txt", "--fail-on-issues", "--format", "json")
        self.assertEqual(gated.returncode, 1)
        self.assertEqual(json.loads(gated.stdout)["issues"], 3)
        missing = self.run_cli("does-not-exist.txt")
        self.assertEqual((missing.returncode, missing.stdout), (2, ""))


if __name__ == "__main__":
    unittest.main()
