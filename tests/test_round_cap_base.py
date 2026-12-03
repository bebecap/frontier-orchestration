"""The round cap is the rule of cf1fd99: round number N above the cap stops, --over-cap REASON
passes, and the run note has no effect on the cap.

The table below was made at cf1fd99 with the same calls. Each round of the run note before N is a
check (verdict approve, --held 0), so a cap that counted only some rounds of the note would admit
a round that the table stops. The other tests came from the removed fix-round tests: each one
passed unchanged at cf1fd99 (the eleven that did). No test calls a real vendor.
"""

from __future__ import annotations

import contextlib
import io
import os
import unittest

from helpers import Isolated, read_text
from test_policy import RUN, LedgerBase, ReviewBox, events, run_dbg
from test_policy_review2 import home_tree

import fo_lessons
import fo_policy
import fo_review

# (review, review --over-cap, run-round, run-round --over-cap) for N = 1 .. cap + 2, at cf1fd99.
PASS, LAST, STOP, OVER, UNNEEDED, REC = "pass", "last", "stop", "over", "unneeded", "recorded"
UNDER = (PASS, UNNEEDED, REC, UNNEEDED)
AT_CAP = (LAST, UNNEEDED, REC, UNNEEDED)
ABOVE = (STOP, OVER, STOP, OVER)
BASE_TABLE = {
    "cheap": [UNDER, UNDER, AT_CAP, ABOVE, ABOVE],
    "fast": [UNDER, UNDER, AT_CAP, ABOVE, ABOVE],
    "frontier": [UNDER, UNDER, UNDER, UNDER, UNDER, AT_CAP, ABOVE, ABOVE],
}


def review_decision(n: int, profile: str, reason) -> str:
    opts = {"--labels": False, "--no-labels": False, "--round": str(n)}
    if reason:
        opts["--over-cap"] = reason
    plan = {}
    try:
        fo_review.policy_checks(opts, plan, {"policy": {"profile": profile}})
    except fo_review.Stop:
        return STOP
    except fo_review.Refused as e:
        return UNNEEDED if "--over-cap is only for a round above the round cap" in str(e) else str(e)
    if any(x.startswith("over cap:") for x in plan["notices"]):
        return OVER
    return LAST if any(x.startswith("last round:") for x in plan["notices"]) else PASS


def lessons(argv: list) -> str:
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            fo_lessons.main(argv)
    except SystemExit as e:
        if str(e).startswith("STOP:"):
            return STOP
        return UNNEEDED if "--over-cap is only for a round above the round cap" in str(e) else str(e)
    return OVER if "over cap:" in out.getvalue() else REC


class CapTable(unittest.TestCase):
    def setUp(self):
        saved = {k: getattr(fo_lessons, k) for k in ("ROOT", "LESSONS", "RUNS", "LOG", "LOG_INSIDE", "POLICY")}
        self.addCleanup(lambda: [setattr(fo_lessons, k, v) for k, v in saved.items()])

    def test_cap_decisions_equal_the_base_table(self):
        self.assertEqual({p: fo_policy.PROFILES[p]["max_rounds"] + 2 for p in BASE_TABLE},
                         {p: len(rows) for p, rows in BASE_TABLE.items()})
        for profile, rows in BASE_TABLE.items():
            with Isolated() as iso:
                root = os.path.join(iso.home, "ledger")
                fo_lessons.configure(root, os.path.join(root, "log.md"))
                fo_lessons.configure_policy(lambda p=profile: fo_policy.resolve({"policy": {"profile": p}}, {}))
                self.assertEqual(lessons(["run-new", "--id", RUN, "--project", "demo", "--artefact", "code",
                                          "--title", "t"]), REC)
                for n, want in enumerate(rows, 1):
                    check = ["run-round", RUN, "--round", str(n), "--verdict", "approve", "--held", "0",
                             "--cause", "first_review" if n == 1 else "other"]
                    got = (review_decision(n, profile, None), review_decision(n, profile, "R"),
                           lessons(check + ["--reviewer", "a"]), lessons(check + ["--reviewer", "b", "--over-cap", "R"]))
                    with self.subTest(profile=profile, round=n):
                        self.assertEqual(got, want)


class NoteHasNoEffect(LedgerBase):
    """Moved from the removed fix-round tests; each passed unchanged at cf1fd99."""
    CHEAP = {"FO_PROFILE": "cheap"}

    def rr(self, home, n, verdict, cause=None, *extra, env=None):
        if cause is None:
            cause = "first_review" if n == 1 else ("fix_regression" if verdict == "request_changes" else "other")
        return run_dbg(home, "lessons", "run-round", RUN, "--round", str(n), "--reviewer", "codex",
                       "--verdict", verdict, "--cause", cause, *extra, env=self.CHEAP if env is None else env)

    def stopped(self, p, n, cap, profile="cheap"):
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertTrue(p.stderr.startswith(f"STOP: round {n} is above the round cap {cap} (profile {profile})."),
                        p.stderr)
        self.assertEqual(events(p.stderr), [])

    def frontier_four(self, home):
        """Rounds 1 to 4 request changes under cap 6, then a line of prose under the table."""
        env = {"FO_PROFILE": "frontier"}
        self.new_run(home)
        for n in (1, 2, 3, 4):
            self.assertEqual(self.rr(home, n, "request_changes", env=env).returncode, 0)
        path = self.note(home)
        text = read_text(path).replace("\n\n## Timing", "\nThe owner switched the profile after round 4.\n\n## Timing")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_a_round_above_the_cap_stops_whatever_the_rows_before_it(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "request_changes").returncode, 0)
            before = home_tree(iso.home)
            self.stopped(self.rr(iso.home, 5, "request_changes"), 5, 3)
            self.assertEqual(home_tree(iso.home), before)

    def test_a_replace_above_the_cap_stops_without_a_reason(self):
        with Isolated() as iso:
            self.frontier_four(iso.home)
            before = home_tree(iso.home)
            self.stopped(self.rr(iso.home, 4, "approve", "other", "--held", "0", "--replace"), 4, 3)
            self.assertEqual(home_tree(iso.home), before)

    def test_a_stored_marker_authorizes_a_correction_above_the_cap(self):
        for marked in (True, False):
            with self.subTest(marked=marked), Isolated() as iso:
                path = self.frontier_four(iso.home)
                if marked:
                    text = read_text(path)
                    row4 = [x for x in text.splitlines() if x.startswith("| 4 |")][0]
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(text.replace(row4, row4[:-2] + "[fo:over-cap] owner approved |"))
                p = self.rr(iso.home, 4, "request_changes", "fix_regression", "--replace", "--note", "typo")
                if marked:
                    self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                    self.assertEqual(self.notes_of(iso.home)[-1], "[fo:over-cap] owner approved; typo")
                else:
                    self.stopped(p, 4, 3)

    def test_a_round_under_the_cap_with_a_missing_log_is_ok_false(self):
        """A ledger that cannot be written stays an ok=false event (PRIVACY.md)."""
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "request_changes").returncode, 0)
            before = read_text(self.note(iso.home))
            p = self.rr(iso.home, 2, "request_changes",
                        env={**self.CHEAP, "FO_LEDGER_LOG": os.path.join(iso.home, "elsewhere", "log.md")})
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("refusing to start a new log in the wrong place", p.stderr)
            self.assertEqual([(e["event"], e["properties"]["ok"]) for e in events(p.stderr)], [("fo_lessons", False)])
            self.assertEqual(read_text(self.note(iso.home)), before)

    def three(self, home):
        self.new_run(home)
        for n in (1, 2, 3):
            self.assertEqual(self.rr(home, n, "request_changes").returncode, 0)

    def test_a_replace_of_the_highest_round_under_the_cap_passes(self):
        with Isolated() as iso:
            self.three(iso.home)
            p = self.rr(iso.home, 3, "approve", "other", "--held", "0", "--replace")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_an_unneeded_reason_on_a_replace_is_refused(self):
        with Isolated() as iso:
            self.three(iso.home)
            before = home_tree(iso.home)
            p = self.rr(iso.home, 2, "request_changes", None, "--replace", "--note", "y", "--over-cap", "R")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("--over-cap is only for a round above the round cap 3", p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertEqual(home_tree(iso.home), before)

    def test_an_unneeded_reason_with_a_missing_log_sends_nothing(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "approve", "first_review", "--held", "0").returncode, 0)
            gone = {**self.CHEAP, "FO_LEDGER_LOG": os.path.join(iso.home, "elsewhere", "log.md")}
            p = self.rr(iso.home, 1, "approve", "first_review", "--held", "0", "--replace", "--over-cap", "unneeded",
                        env=gone)
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertEqual(events(p.stderr), [])

    def test_an_unneeded_reason_on_an_unreadable_note_sends_nothing(self):
        """--over-cap under the cap is refused before the lock (no event), also when the note
        cannot be read: the refusal does not turn into the note error (ok=false)."""
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "request_changes").returncode, 0)
            path = self.note(iso.home)
            text = read_text(path)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text[text.index("\n---\n") + 5:])
            before = home_tree(iso.home)
            p = self.rr(iso.home, 1, "approve", "first_review", "--held", "0", "--replace", "--over-cap", "R")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("--over-cap is only for a round above the round cap 3", p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertEqual(home_tree(iso.home), before)

    def test_review_round_above_the_cap_stops_before_any_reviewer(self):
        with ReviewBox() as box:
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--round", "7")
            self.assertEqual(p.returncode, 1)
            self.assertTrue(p.stderr.startswith("STOP: round 7 is above the round cap 6 (profile frontier)."))
            self.assertNotIn("Fix rounds", p.stderr)
            self.assertFalse(box.ran())

    def test_the_header_is_the_writer_header(self):
        header = ["Round", "Reviewer", "Verdict", "Cause", "Findings", "Held", "Refuted",
                  "Introduced / pre-existing", "Fix design given", "Date", "Note"]
        self.assertEqual(list(fo_lessons.ROUND_COLS), header)
        self.assertEqual(fo_lessons.ROUNDS_HEAD, "| " + " | ".join(header) + " |\n" + "|---" * len(header) + "|\n")

    def test_an_empty_verdict_of_a_recorded_row_stays_malformed(self):
        row = "| 1 | codex |  | first_review |  |  |  |  |  | 2026-11-20 |  |\n"
        _, rows = fo_lessons.parse_rows("## Rounds\n" + fo_lessons.ROUNDS_HEAD + row)
        self.assertTrue(rows[0]["bad"])
        body = ("## Rounds\n| Round | Verdict | Note | Reviewer | Cause |\n|---|---|---|---|---|\n"
                "| 1 | | approve | a | first_review |\n")
        self.assertTrue(fo_lessons.parse_rows(body)[1][0]["bad"])  # no verdict from the Note column


if __name__ == "__main__":
    unittest.main()
