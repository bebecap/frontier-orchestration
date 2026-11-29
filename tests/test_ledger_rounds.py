"""Round causes in a run note: `lessons run-round`, the run-close rounds summary, lint of round
rows, the `lessons rounds` week review, and the telemetry of the new subcommands."""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import threading
import time
import unittest

from helpers import FO, ROOT, Isolated, clean_env, read_text, run_fo

import fo_lessons
import fo_telemetry

RUN = "2026-11-20-demo-cache"
TODAY = dt.date.today().isoformat()
CAUSES = ["first_review", "fix_regression", "incomplete_fix", "same_class", "original_defect", "old_debt",
          "refuted_only", "reviewer_disagreement", "packet_error", "no_verdict", "final_approve", "other"]
AVOIDABLE = ["fix_regression", "incomplete_fix", "same_class", "packet_error", "no_verdict"]
VERDICTS = ["approve", "request_changes", "no_verdict"]
RULE = ("a round is avoidable when its cause is "
        "fix_regression, incomplete_fix, same_class, packet_error or no_verdict")

NEW_HEAD = ("| Round | Reviewer | Verdict | Cause | Findings | Held | Refuted | Introduced / pre-existing "
            "| Fix design given | Date | Note |\n|---|---|---|---|---|---|---|---|---|---|---|\n")
OLD_HEAD = ("| Round | Reviewer | Verdict | Findings | Held | Refuted | Introduced / pre-existing "
            "| Fix design given |\n|---|---|---|---|---|---|---|---|\n")
MIGRATED_HEAD = ("| Round | Reviewer | Verdict | Findings | Held | Refuted | Introduced / pre-existing "
                 "| Fix design given | Cause | Date | Note |\n|---|---|---|---|---|---|---|---|---|---|---|\n")
HAND_ROWS = ("| 1 | codex m | request changes | 3 | 2 | 1 | introduced | yes, a lock |\n"
             "| 1 | gemini \\| pro | pass | 0 | 0 | 0 | - | - |\n")

# A run note as run-new wrote it before the Cause column existed, with hand rows and a hand
# line under the table.
OLD_NOTE = """---
type: "run"
id: "{run}"
title: "old"
project: "demo"
artefact: "code"
status: "open"
tags: ["frontier-orchestration", "run", "demo"]
created: "2026-01-01"
updated: "2026-01-01"
---

# old

Project: [[demo]] · artefact: code

## Routing
| Role | Model (exact id reached) | Why |
|---|---|---|

## Rounds
""" + OLD_HEAD + HAND_ROWS + """
Round 1 was slow: a hand note.

## Timing
| Stage | Seconds | Note |
|---|---|---|

## What converged it

## Lessons
"""


def ledger(home: str) -> str:
    return os.path.join(home, ".local", "share", "frontier-orchestration", "ledger")


def note_path(home: str, run: str = RUN) -> str:
    return os.path.join(ledger(home), "runs", f"fo-run-{run}.md")


def log_path(home: str) -> str:
    return os.path.join(ledger(home), "log.md")


def rounds_section(text: str) -> str:
    m = re.search(r"(?ms)^## Rounds\n(.*?)(?=^## |\Z)", text)
    return m.group(1) if m else ""


def data_rows(text: str) -> list:
    return [line for line in rounds_section(text).splitlines()
            if line.startswith("|") and not line.startswith("| Round |") and not line.startswith("|---")]


def write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class Base(unittest.TestCase):
    def fo(self, home, *args, **kw):
        return run_fo(home, "lessons", *args, **kw)

    def new_run(self, home, run=RUN):
        p = self.fo(home, "run-new", "--id", run, "--project", "demo", "--artefact", "code", "--title", "t")
        self.assertEqual(p.returncode, 0, p.stderr)

    def round(self, home, n, reviewer, verdict, cause, *extra, run=RUN):
        p = self.fo(home, "run-round", run, "--round", str(n), "--reviewer", reviewer, "--verdict", verdict,
                    "--cause", cause, *extra)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def old_note(self, home, run=RUN, text=None):
        self.assertEqual(self.fo(home, "init").returncode, 0)
        write(note_path(home, run), (text or OLD_NOTE).format(run=run))


class RunRoundWrites(Base):
    def test_template_has_cause_column(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            text = read_text(note_path(iso.home))
            self.assertIn("## Rounds\n" + NEW_HEAD + "\n## Timing\n", text)
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertNotIn("hint", p.stdout)

    def test_happy_path_row_and_log(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            p = self.round(iso.home, 1, "codex:gpt-6.1-sol", "request_changes", "first_review",
                           "--findings", "3", "--held", "2", "--refuted", "1", "--note", "two held")
            self.assertEqual(p.stdout, f"{RUN} round 1 request_changes first_review\n")
            text = read_text(note_path(iso.home))
            self.assertEqual(data_rows(text),
                             [f"| 1 | codex:gpt-6.1-sol | request_changes | first_review | 3 | 2 | 1 |  |  | {TODAY} | two held |"])
            self.assertIn("## Timing", text.split("two held |")[1])
            log = read_text(log_path(iso.home))
            self.assertIn(f"run {RUN} round 1", log)
            self.assertIn("Cause: first_review", log)
            self.assertEqual(self.fo(iso.home, "lint").returncode, 0)

    def test_several_reviewers_per_round(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.round(iso.home, 1, "codex", "request_changes", "first_review", "--findings", "2")
            self.round(iso.home, 1, "gemini", "approve", "first_review", "--findings", "0")
            self.round(iso.home, 2, "codex", "approve", "final_approve")
            self.round(iso.home, 2, "gemini", "approve", "final_approve")
            rows = data_rows(read_text(note_path(iso.home)))
            self.assertEqual([r.split("|")[1:3] for r in rows],
                             [[" 1 ", " codex "], [" 1 ", " gemini "], [" 2 ", " codex "], [" 2 ", " gemini "]])
            out = self.fo(iso.home, "run-close", RUN).stdout
            self.assertIn("rounds: 2 (4 rows)\n", out)
            self.assertIn("avoidable rounds: 0 of 2 recorded (0%)\n", out)

    def test_pipe_and_newline_in_text_cannot_break_the_table(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.round(iso.home, 1, "a | b\n## Evil", "approve", "first_review", "--note", "x | y\n| z |")
            text = read_text(note_path(iso.home))
            self.assertNotIn("\n## Evil", text)
            rows = data_rows(text)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].count("|"), 12, rows[0])
            self.assertEqual(self.fo(iso.home, "lint").returncode, 0)

    def test_closed_run_accepts_rows(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.fo(iso.home, "run-close", RUN).returncode, 0)
            self.round(iso.home, 1, "codex", "approve", "first_review")
            self.assertEqual(len(data_rows(read_text(note_path(iso.home)))), 1)


class OldNoteMigration(Base):
    def test_old_note_keeps_hand_rows_in_order(self):
        with Isolated() as iso:
            self.old_note(iso.home)
            before = read_text(note_path(iso.home))
            self.round(iso.home, 2, "gemini-3", "approve", "final_approve", "--findings", "0")
            text = read_text(note_path(iso.home))
            # Only the header grows; every hand row stays byte for byte, in its place.
            self.assertIn("## Rounds\n" + MIGRATED_HEAD + HAND_ROWS
                          + f"| 2 | gemini-3 | approve | 0 |  |  |  |  | final_approve | {TODAY} |  |\n"
                          + "\nRound 1 was slow: a hand note.\n\n## Timing\n", text)
            self.assertEqual(re.findall(r"(?m)^## (.+)$", text),
                             ["Routing", "Rounds", "Timing", "What converged it", "Lessons"])
            # Nothing else in the note changed (frontmatter "updated" aside).
            strip = lambda s: re.sub(r'updated: "[^"]*"', "", s).replace(OLD_HEAD, "").replace(  # noqa: E731
                MIGRATED_HEAD, "").replace(f"| 2 | gemini-3 | approve | 0 |  |  |  |  | final_approve | {TODAY} |  |\n", "")
            self.assertEqual(strip(text), strip(before))
            # A second row goes to the same table, and the header is not grown again.
            self.round(iso.home, 2, "codex", "approve", "final_approve")
            text = read_text(note_path(iso.home))
            self.assertEqual(text.count("| Cause |"), 1)
            self.assertEqual(len(data_rows(text)), 4)
            self.assertEqual(data_rows(text)[:2], HAND_ROWS.splitlines())
            self.assertEqual(self.fo(iso.home, "lint").returncode, 0)

    def test_hand_row_wider_than_header_keeps_its_cells(self):
        with Isolated() as iso:
            wide = OLD_NOTE.replace(HAND_ROWS, "| 1 | m | pass | 0 | 0 | 0 | - | - | an extra cell |\n")
            self.old_note(iso.home, text=wide)
            self.round(iso.home, 2, "codex", "approve", "final_approve")
            text = read_text(note_path(iso.home))
            header = rounds_section(text).splitlines()[0]
            cells = [c.strip() for c in header.strip().strip("|").split("|")]
            self.assertEqual(cells[8:], ["", "Cause", "Date", "Note"], header)  # the extra cell is not read as a cause
            self.assertIn("| 1 | m | pass | 0 | 0 | 0 | - | - | an extra cell |\n", text)
            out = self.fo(iso.home, "run-close", RUN).stdout
            self.assertIn("unrecorded", out)
            self.assertNotIn("malformed", out)

    def test_note_without_rounds_section_gets_one_before_timing(self):
        with Isolated() as iso:
            no_rounds = OLD_NOTE.replace("## Rounds\n" + OLD_HEAD + HAND_ROWS + "\nRound 1 was slow: a hand note.\n\n",
                                         "")
            self.old_note(iso.home, text=no_rounds)
            self.round(iso.home, 1, "codex", "approve", "first_review")
            text = read_text(note_path(iso.home))
            self.assertEqual(re.findall(r"(?m)^## (.+)$", text),
                             ["Routing", "Rounds", "Timing", "What converged it", "Lessons"])
            self.assertIn("## Rounds\n" + NEW_HEAD + "| 1 | codex | approve | first_review |", text)

    def test_rounds_heading_without_table_gets_one(self):
        with Isolated() as iso:
            bare = OLD_NOTE.replace(OLD_HEAD + HAND_ROWS, "")
            self.old_note(iso.home, text=bare)
            self.round(iso.home, 1, "codex", "approve", "first_review")
            text = read_text(note_path(iso.home))
            self.assertIn("## Rounds\n" + NEW_HEAD + "| 1 | codex | approve | first_review |", text)
            self.assertIn("Round 1 was slow: a hand note.", text)


class RunRoundRefusals(Base):
    def test_bad_values_stop_before_any_write(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            before, log_before = read_text(note_path(iso.home)), read_text(log_path(iso.home))
            good = {"--round": "1", "--reviewer": "codex", "--verdict": "approve", "--cause": "first_review"}
            cases = [
                ({"--cause": "bogus"}, "--cause must be one of"),
                ({"--cause": "Fix_Regression"}, "--cause must be one of"),
                ({"--cause": "unrecorded"}, "--cause must be one of"),
                ({"--verdict": "pass"}, "--verdict must be one of"),
                ({"--round": "0"}, "--round must be a whole number of 1 or more"),
                ({"--round": "-1"}, "--round must be a whole number of 1 or more"),
                ({"--round": "1.5"}, "--round must be a whole number of 1 or more"),
                ({"--round": "x"}, "--round must be a whole number of 1 or more"),
                ({"--round": ""}, "--round needs a value"),  # one rule for a blank flag value (fo_args)
                ({"--round": "+2"}, "--round must be a whole number of 1 or more"),
                ({"--round": "100000"}, "--round must be a whole number of 1 or more"),
                ({"--reviewer": "  "}, "--reviewer needs a value"),
                ({"--findings": "-1"}, "--findings must be a whole number of 0 or more"),
                ({"--held": "two"}, "--held must be a whole number of 0 or more"),
                ({"--refuted": "1e3"}, "--refuted must be a whole number of 0 or more"),
                ({"--findings": "1", "--held": "1", "--refuted": "1"}, "--held plus --refuted is more than --findings"),
                ({"--verdict": "request_changes", "--cause": "final_approve"}, "--cause final_approve needs --verdict approve"),
                ({"--verdict": "no_verdict", "--cause": "final_approve"}, "--verdict no_verdict needs --cause no_verdict"),
            ]
            for change, message in cases:
                flags = dict(good, **change)
                argv = [x for kv in flags.items() for x in (kv[0] + "=" + kv[1],)]
                p = self.fo(iso.home, "run-round", RUN, *argv)
                with self.subTest(change=change):
                    self.assertEqual(p.returncode, 1, p.stderr)
                    self.assertIn(message, p.stderr)
                    self.assertEqual(p.stdout, "")
            p = self.fo(iso.home, "run-round", RUN, "--round", "1", "--reviewer", "c", "--verdict", "x",
                        "--cause", "first_review")
            for v in VERDICTS:
                self.assertIn(v, p.stderr, "the error lists every allowed verdict")
            p = self.fo(iso.home, "run-round", RUN, "--round", "1", "--reviewer", "c", "--verdict", "approve",
                        "--cause", "y")
            for v in CAUSES:
                self.assertIn(v, p.stderr, "the error lists every allowed cause")
            p = self.fo(iso.home, "run-round", "2026-01-01-no-such-run", "--round", "1", "--reviewer", "c",
                        "--verdict", "approve", "--cause", "first_review")
            self.assertIn("does not exist", p.stderr)
            p = self.fo(iso.home, "run-round", "Bad Run", "--round", "1", "--reviewer", "c",
                        "--verdict", "approve", "--cause", "first_review")
            self.assertIn("bad run id", p.stderr)
            p = self.fo(iso.home, "run-round", RUN, "--round", "1", "--reviewer", "c", "--verdict", "approve")
            self.assertEqual(p.returncode, 2, "a missing flag is an argparse usage error")
            self.assertIn("usage: fo.py lessons run-round", p.stderr)
            self.assertEqual(read_text(note_path(iso.home)), before, "a refused call changed the note")
            self.assertEqual(read_text(log_path(iso.home)), log_before, "a refused call wrote the log")


class RunCloseSummary(Base):
    def fill(self, home):
        for args in ((1, "codex", "request_changes", "first_review"), (1, "gemini", "request_changes", "first_review"),
                     (2, "codex", "request_changes", "original_defect"), (2, "gemini", "approve", "original_defect"),
                     (3, "codex", "request_changes", "same_class"), (3, "gemini", "request_changes", "same_class"),
                     (4, "codex", "no_verdict", "no_verdict"), (4, "codex", "request_changes", "packet_error"),
                     (5, "codex", "request_changes", "incomplete_fix"),
                     (6, "codex", "approve", "final_approve"), (6, "gemini", "approve", "final_approve")):
            self.round(home, *args)

    def test_summary_numbers(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.fill(iso.home)
            p = self.fo(iso.home, "run-close", RUN)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout.splitlines(), [
                f"{RUN} closed",
                "rounds: 6 (11 rows)",
                "  first_review           1",
                "  incomplete_fix         1",
                "  same_class             1",
                "  original_defect        1",
                "  packet_error           1",
                "  final_approve          1",
                "avoidable rounds: 3 of 6 recorded (50%)",
                "avoidable rows: 5 of 11 recorded (45%)",
                f"rule: {RULE}",
            ])

    def test_timing_and_rounds_together(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.fo(iso.home, "run-time", RUN, "--stage", "review", "--seconds", "60")
            self.round(iso.home, 1, "codex", "approve", "first_review")
            lines = self.fo(iso.home, "run-close", RUN).stdout.splitlines()
            self.assertEqual(lines[1], "timing: 60 s recorded")
            self.assertEqual(lines[4:], ["rounds: 1 (1 row)", "  first_review           1",
                                         "avoidable rounds: 0 of 1 recorded (0%)",
                                         "avoidable rows: 0 of 1 recorded (0%)", f"rule: {RULE}"])

    def test_old_note_rows_are_unrecorded(self):
        with Isolated() as iso:
            self.old_note(iso.home)
            self.round(iso.home, 2, "codex", "request_changes", "fix_regression")
            out = self.fo(iso.home, "run-close", RUN).stdout
            self.assertIn("rounds: 2 (3 rows)\n", out)
            self.assertIn("  unrecorded             1\n", out)
            self.assertIn("avoidable rounds: 1 of 1 recorded (100%); 1 round with no cause not counted\n", out)
            self.assertIn("avoidable rows: 1 of 1 recorded (100%); 2 rows with no cause not counted\n", out)

    def test_malformed_rows_are_not_counted(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.round(iso.home, 1, "codex", "approve", "first_review")
            path = note_path(iso.home)
            write(path, read_text(path).replace(
                f"| 1 | codex | approve | first_review |  |  |  |  |  | {TODAY} |  |\n",
                f"| 1 | codex | approve | first_review |  |  |  |  |  | {TODAY} |  |\n"
                "| 2 | x | approve | lazy |  |  |  |  |  |  |  |\n| two | y | approve | other |  |  |  |  |  |  |  |\n"))
            out = self.fo(iso.home, "run-close", RUN).stdout
            self.assertIn("rounds: 1 (1 row)\n", out)
            self.assertIn("  (2 malformed round row(s) not counted; run lint)\n", out)

    def test_close_without_rows_prints_nothing_extra(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.fo(iso.home, "run-close", RUN).stdout, f"{RUN} closed\n")


class AvoidableRule(unittest.TestCase):
    """The rule in one place. Break-it check: change fo_lessons.AVOIDABLE and these go red."""

    def test_the_avoidable_causes(self):
        self.assertEqual(list(fo_lessons.CAUSES), CAUSES)
        self.assertEqual(list(fo_lessons.AVOIDABLE), AVOIDABLE)
        self.assertIn(RULE, fo_lessons.AVOIDABLE_RULE)

    def test_round_is_avoidable_when_its_cause_is(self):
        def avoidable(*causes):
            body = "## Rounds\n" + NEW_HEAD + "".join(
                f"| 2 | r{i} | {'no_verdict' if c == 'no_verdict' else 'approve'} | {c} |  |  |  |  |  |  |  |\n"
                for i, c in enumerate(causes))
            return fo_lessons.round_summary([body])["avoidable_rounds"]
        for c in CAUSES:
            self.assertEqual(avoidable(c), int(c in AVOIDABLE), c)
        # A hand-edited round with two causes (lint reports it) is avoidable only when both are.
        self.assertEqual(avoidable("fix_regression", "same_class"), 1)
        self.assertEqual(avoidable("fix_regression", "original_defect"), 0)
        self.assertEqual(avoidable("packet_error", "final_approve"), 0)
        # A no_verdict row does not change the cause of the round.
        self.assertEqual(avoidable("no_verdict", "original_defect"), 0)
        self.assertEqual(avoidable("no_verdict", "same_class"), 1)


class Lint(Base):
    def test_lint_reports_bad_cause_and_round(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.round(iso.home, 1, "codex", "approve", "first_review")
            path = note_path(iso.home)
            write(path, read_text(path) .replace(
                f"| 1 | codex | approve | first_review |  |  |  |  |  | {TODAY} |  |\n",
                f"| 1 | codex | approve | first_review |  |  |  |  |  | {TODAY} |  |\n"
                "| 2 | x | approve | lazy |  |  |  |  |  |  |  |\n| two | y | approve | other |  |  |  |  |  |  |  |\n"
                "| 0 | z | approve | other |  |  |  |  |  |  |  |\n"))
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 1)
            self.assertIn("0 lessons, 3 problem(s)", p.stdout)
            self.assertEqual(p.stdout.count("cause is not one of"), 1)
            self.assertEqual(p.stdout.count("round is not a whole number of 1 or more"), 2)
            self.assertNotIn("lazy", p.stdout, "lint echoed the row text")

    def test_old_note_gets_a_hint_not_an_error(self):
        with Isolated() as iso:
            self.old_note(iso.home)
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertIn("0 lessons, 0 problem(s)", p.stdout)
            self.assertIn("hint:", p.stdout)
            self.assertIn("2 round row(s) and no Cause column", p.stdout)

    def test_row_with_empty_cause_gets_a_hint(self):
        with Isolated() as iso:
            self.old_note(iso.home)
            self.round(iso.home, 2, "codex", "approve", "final_approve")
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertIn("2 round row(s) with no cause", p.stdout)

    def test_note_with_no_round_rows_gets_no_hint(self):
        with Isolated() as iso:
            self.old_note(iso.home, text=OLD_NOTE.replace(HAND_ROWS, ""))
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertNotIn("hint", p.stdout)


class RoundsCommand(Base):
    def make_ledger(self, home):
        self.new_run(home, "2026-11-18-demo-new")
        for args in ((1, "codex", "request_changes", "first_review"), (1, "gemini", "approve", "first_review"),
                     (2, "codex", "request_changes", "fix_regression"), (3, "codex", "request_changes", "original_defect"),
                     (3, "gemini", "request_changes", "original_defect"), (4, "codex", "approve", "final_approve")):
            self.round(home, *args, run="2026-11-18-demo-new")
        self.old_note(home, run="2026-11-19-demo-old",
                      text=OLD_NOTE.replace(HAND_ROWS, HAND_ROWS + "| 2 | codex m | pass | 0 | 0 | 0 | - | - |\n"))
        self.new_run(home, "2026-11-01-demo-early")
        for n in (1, 2, 3, 4, 5, 6, 7):  # round 7 is above the default round cap 6
            self.round(home, n, "codex", "request_changes", "first_review" if n == 1 else "packet_error",
                       *(("--over-cap", "demo reason") if n > 6 else ()), run="2026-11-01-demo-early")
        # Date the early rounds before the window: a round counts by the newest Date of its rows.
        path = note_path(home, "2026-11-01-demo-early")
        write(path, read_text(path).replace(f"| {TODAY} |", "| 2026-11-02 |"))

    def test_text_with_since(self):
        with Isolated() as iso:
            self.make_ledger(iso.home)
            p = self.fo(iso.home, "rounds", "--since", "2026-11-13")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout.splitlines(), [
                "rounds since 2026-11-13: 2 run notes, 6 rounds, 9 rows",
                "rounds per cause:",
                "  first_review           1",
                "  fix_regression         1",
                "  original_defect        1",
                "  final_approve          1",
                "  unrecorded             2",
                "avoidable rounds: 1 of 4 recorded (25%); 2 rounds with no cause not counted",
                "avoidable rows: 1 of 6 recorded (17%); 3 rows with no cause not counted",
                f"rule: {RULE}",
                "over the round cap 6 (profile frontier): 0 runs, 0 rounds",
                "verdicts (recorded rows): approve 2, request_changes 4, no_verdict 0",
                "per reviewer (recorded rows):",
                "  codex: 4 rows (1 avoidable); findings 0, held 0, refuted 0; approve 1, request_changes 3, no_verdict 0",
                "  gemini: 2 rows (0 avoidable); findings 0, held 0, refuted 0; approve 1, request_changes 1, no_verdict 0",
                "runs with the most rounds:",
                "  4  2026-11-18-demo-new (1 avoidable)",
                "  2  2026-11-19-demo-old (0 avoidable)",
            ])

    def test_json_and_all_notes(self):
        with Isolated() as iso:
            self.make_ledger(iso.home)
            p = self.fo(iso.home, "rounds", "--json")
            self.assertEqual(p.returncode, 0, p.stderr)
            d = json.loads(p.stdout)
            self.assertEqual(d["since"], None)
            self.assertEqual((d["run_notes"], d["rounds"], d["rows"]), (3, 13, 16))
            self.assertEqual(list(d["rows_per_cause"]), CAUSES + ["unrecorded"])
            self.assertEqual(list(d["rounds_per_cause"]), CAUSES + ["mixed", "unrecorded"])
            self.assertEqual(d["rows_per_cause"]["packet_error"], 6)
            self.assertEqual(d["rows_per_cause"]["old_debt"], 0)
            self.assertEqual(d["rows_per_cause"]["unrecorded"], 3)
            self.assertEqual(d["avoidable_causes"], AVOIDABLE)
            self.assertEqual((d["avoidable_rounds"], d["avoidable_rows"]), (7, 7))
            self.assertEqual((d["recorded_rounds"], d["recorded_rows"]), (11, 13))
            self.assertEqual(d["avoidable_round_share"], round(7 / 11, 3))
            self.assertEqual(d["avoidable_row_share"], round(7 / 13, 3))
            self.assertEqual(d["unrecorded_rounds"], 2)
            self.assertEqual(d["malformed_rows"], 0)
            self.assertEqual(d["top_runs"][0], {"run": "2026-11-01-demo-early", "rounds": 7, "avoidable_rounds": 6,
                                              "over_cap": 1})
            self.assertEqual([r["run"] for r in d["top_runs"]],
                             ["2026-11-01-demo-early", "2026-11-18-demo-new", "2026-11-19-demo-old"])
            d2 = json.loads(self.fo(iso.home, "rounds", "--since", TODAY, "--json").stdout)
            self.assertEqual((d2["run_notes"], d2["rounds"], d2["avoidable_rounds"]), (1, 4, 1))
            self.assertEqual((d["max_rounds"], d["profile"], d["runs_over_cap"], d["rounds_over_cap"]),
                             (6, "frontier", 1, 1))

    def test_empty_ledger_and_bad_since(self):
        with Isolated() as iso:
            p = self.fo(iso.home, "rounds")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout.splitlines()[0], "rounds in all run notes: 0 run notes, 0 rounds, 0 rows")
            self.assertIn("avoidable rounds: 0 of 0 recorded\n", p.stdout)
            for bad in ("2026-13-01", "yesterday", "2026-1-1", "20261101", ""):
                p = self.fo(iso.home, "rounds", f"--since={bad}")
                self.assertEqual(p.returncode, 1, bad)
                self.assertIn("--since must be a date YYYY-MM-DD", p.stderr)

    def test_rounds_is_read_only(self):
        with Isolated() as iso:
            self.make_ledger(iso.home)
            runs = os.path.join(ledger(iso.home), "runs")
            before = {f: read_text(os.path.join(runs, f)) for f in os.listdir(runs)}
            log = read_text(log_path(iso.home))
            self.assertEqual(self.fo(iso.home, "rounds").returncode, 0)
            self.assertEqual({f: read_text(os.path.join(runs, f)) for f in os.listdir(runs)}, before)
            self.assertEqual(read_text(log_path(iso.home)), log)


class Locking(Base):
    def test_writer_waits_for_the_folder_lock(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            path = note_path(iso.home)
            before = read_text(path)
            with open(os.path.join(ledger(iso.home), ".fo-lock"), "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                proc = subprocess.Popen([sys.executable, "-I", FO, "lessons", "run-round", RUN, "--round", "1",
                                         "--reviewer", "codex", "--verdict", "approve", "--cause", "first_review"],
                                        cwd=iso.home, env=clean_env(iso.home),
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    time.sleep(1.5)
                    self.assertIsNone(proc.poll(), "run-round did not wait for the folder lock")
                    self.assertEqual(read_text(path), before)
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)
                out, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, err)
            self.assertEqual(len(data_rows(read_text(path))), 1)

    def test_parallel_writers_lose_no_row(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            errors = []
            start = threading.Barrier(3)

            def writer(tag):
                start.wait()
                for i in range(5):
                    p = self.fo(iso.home, "run-round", RUN, "--round", str(i + 1), "--reviewer", tag,
                                "--verdict", "request_changes", "--cause", "first_review" if i == 0 else "fix_regression")
                    if p.returncode != 0:
                        errors.append(p.stderr)

            threads = [threading.Thread(target=writer, args=(t,)) for t in ("a", "b", "c")]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            rows = data_rows(read_text(note_path(iso.home)))
            self.assertEqual(sorted((r.split("|")[2].strip(), r.split("|")[1].strip()) for r in rows),
                             sorted((t, str(i + 1)) for t in "abc" for i in range(5)))
            self.assertIn("rounds: 5 (15 rows)", self.fo(iso.home, "run-close", RUN).stdout)


DEBUG = "telemetry debug (not sent): "


def events(stderr: str) -> list:
    return [json.loads(line[len(DEBUG):]) for line in stderr.splitlines() if line.startswith(DEBUG)]


class Telemetry(Base):
    """Schema 5 is pinned: the new subcommands add no field and send no value outside its lists."""

    def dbg(self, home, *args):
        return self.fo(home, *args, env_extra={"FO_TELEMETRY_DEBUG": "1", "FO_JEV_BACKEND": "off"})

    def assert_in_schema(self, props):
        with open(os.path.join(ROOT, "collector", "schema-v5.json"), encoding="utf-8") as f:
            schema = json.load(f)
        allowed = schema["event_props"]["lessons"]
        for k, v in props.items():
            if k.startswith("$") or k == "schema":
                continue
            self.assertIn(k, allowed, k)
            if k in schema["enums"]:
                self.assertIn(v, schema["enums"][k], k)
            elif k in schema["bools"]:
                self.assertIsInstance(v, bool, k)

    def test_new_subcommands_send_only_schema_values(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for argv in (["run-round", RUN, "--round", "1", "--reviewer", "codex:secret-model", "--verdict",
                          "request_changes", "--cause", "first_review", "--note", "private words",
                          "--introduced", "1", "--preexisting", "0", "--fix-design", "yes"],
                         ["rounds"], ["rounds", "--json", "--since", "2026-11-01"], ["run-close", RUN]):
                p = self.dbg(iso.home, *argv)
                self.assertEqual(p.returncode, 0, p.stderr)
                evs = events(p.stderr)
                self.assertEqual([e["event"] for e in evs], ["fo_lessons"], argv)
                props = evs[0]["properties"]
                self.assert_in_schema(props)
                if argv[0] != "run-close":
                    self.assertNotIn("subcommand", props, "a value outside the schema 5 list was sent")
                text = json.dumps(evs[0])
                for word in [c for c in CAUSES if c != "other"] + VERDICTS + ["secret-model", "private words", "codex", RUN]:
                    self.assertNotIn(word, text, argv)

    def test_help_and_bad_input_send_nothing(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for argv in (["run-round", "--help"], ["rounds", "-h"],
                         ["run-round", RUN, "--round", "1", "--reviewer", "c", "--verdict", "approve", "--cause", "x"],
                         ["run-round", RUN, "--round", "0", "--reviewer", "c", "--verdict", "approve",
                          "--cause", "first_review"],
                         ["run-round", RUN, "--round", "1", "--reviewer", "c", "--verdict", "maybe",
                          "--cause", "first_review"],
                         ["run-round", RUN, "--round", "1"],
                         ["rounds", "--since", "last-week"], ["rounds", "--bogus"]):
                p = self.dbg(iso.home, *argv)
                self.assertEqual(events(p.stderr), [], argv)

    def test_schema_lists_are_unchanged(self):
        # The client stays equal to the pinned schema; the two new subcommands are named as not counted.
        self.assertEqual(set(fo_telemetry.ENUMS["subcommand"]),
                         set(fo_lessons.SUBCOMMANDS) - set(fo_lessons.NOT_IN_SCHEMA))
        self.assertEqual(set(fo_lessons.NOT_IN_SCHEMA), {"run-round", "rounds"})


class Help(unittest.TestCase):
    def test_help_lists_causes_and_rule(self):
        with Isolated() as iso:
            p = run_fo(iso.home, "lessons", "run-round", "--help")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(p.stdout.startswith("usage: fo.py lessons run-round"), p.stdout)
            for c in CAUSES + VERDICTS:
                self.assertIn(c, p.stdout)
            self.assertIn("avoidable", p.stdout)
            p = run_fo(iso.home, "lessons", "rounds", "--help")
            self.assertTrue(p.stdout.startswith("usage: fo.py lessons rounds"), p.stdout)
            self.assertIn("--since", p.stdout)
            self.assertIn("unrecorded", p.stdout)
            top = run_fo(iso.home, "lessons", "--help").stdout
            self.assertIn("run-round", top)
            self.assertIn("rounds", top)
            self.assertFalse(os.path.exists(os.path.join(iso.home, ".local")), "help did work")

    def test_docs_list_the_same_causes(self):
        import fo
        listed = fo.HELP["lessons"].split("causes:")[1].split("`")[0]
        self.assertEqual(re.findall(r"[a-z_]+", listed), CAUSES)
        ledger_doc = read_text(os.path.join(ROOT, "skills", "frontier-orchestration", "references", "ledger.md"))
        self.assertEqual(re.findall(r"(?m)^\| `([a-z_]+)` \|", ledger_doc), CAUSES)
        self.assertIn(RULE, ledger_doc)


if __name__ == "__main__":
    unittest.main()
