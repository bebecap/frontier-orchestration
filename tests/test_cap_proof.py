"""The round cap trusts only a Rounds section that proves the count (Gate D).

One decision: K = F + 1 when the run note PROVES F, the fix rounds before round N; else K = N.
Every cap check is round_check(K). F counts only rounds below N, so K is never above N: the new
build never refuses a round that the reference rule (N above the cap) admits, except the
downgrade check of `run-round --replace`. A note that proves nothing is never refused for that:
the cap uses N, and one stderr line says so.

The differential test does not ask the code whether a note proves its count: it renders notes
from a model with a known count, and labels each text mutation that must break the proof.
Vendor CLIs are fake shell scripts; no test calls a real vendor.
"""

from __future__ import annotations

import fcntl
import json
import os
import random
import re
import subprocess
import sys
import time
import unittest
from unittest import mock

from helpers import FO, SKILL, Isolated, clean_env, read_text
from test_policy import RUN, LedgerBase, ReviewBox, events, pol, run_dbg, write_config
from test_policy_review2 import home_tree

import fo_lessons
import fo_policy

DAY = "2026-11-20"
# The header that run-round writes, pinned as a literal list: the proof compares the whole tuple.
HEADER = ["Round", "Reviewer", "Verdict", "Cause", "Findings", "Held", "Refuted",
          "Introduced / pre-existing", "Fix design given", "Date", "Note"]
HEAD = "| " + " | ".join(HEADER) + " |\n" + "|---" * len(HEADER) + "|\n"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def line(k, reviewer, verdict, held, cause=None, note=""):
    """One recorded row in the writer's form. held None = an empty Held cell."""
    if cause is None:
        cause = "first_review" if k == 1 else "other"
    h = "" if held is None else str(held)
    return f"| {k} | {reviewer} | {verdict} | {cause} |  | {h} |  |  |  | {DAY} | {note} |\n"


def note_text(section: str) -> str:
    """A run note body around a Rounds section (the form that run-new writes)."""
    return ("\n# t\n\n## Routing\n| Role | Model (exact id reached) | Why |\n|---|---|---|\n\n"
            "## Rounds\n" + section + "\n## Timing\n| Stage | Seconds | Note |\n|---|---|---|\n\n## Lessons\n")


def put_section(path: str, section: str) -> None:
    """Replace the Rounds section of a run note file (a hand edit)."""
    text = read_text(path)
    new = re.sub(r"(?ms)(^## Rounds\n).*?(?=^## )", lambda m: m.group(1) + section + "\n", text, count=1)
    assert new != text
    with open(path, "w", encoding="utf-8") as f:
        f.write(new)


# ---------- the model and its oracle ----------

def oracle(rows, n):
    """(proven, F) of a model: rows are (round, reviewer, verdict, held). Written from the rule of
    ruling R2, not from the code: rounds 1..n-1 each have an approve or request_changes row, and
    every approve row of those rounds has a Held number; F counts those rounds with a
    request_changes row or a Held above 0."""
    for k in range(1, n):
        mine = [r for r in rows if r[0] == k]
        if not any(r[2] in ("approve", "request_changes") for r in mine):
            return False, None
        if any(r[2] == "approve" and r[3] is None for r in mine):
            return False, None
    return True, sum(1 for k in range(1, n)
                     if any(r[2] == "request_changes" or (r[3] or 0) > 0 for r in rows if r[0] == k))


def model(rng, length):
    rows = []
    for k in range(1, length + 1):
        for who in rng.sample(["a", "b"], rng.choice([1, 1, 2])):
            v = rng.choice(["approve", "approve", "request_changes", "no_verdict"])
            held = rng.choice([0, 0, 0, 1, 2]) if v == "approve" or rng.random() < 0.4 else None
            rows.append((k, who, v, held))
        if not any(r[0] == k and r[2] in ("approve", "request_changes") for r in rows):
            rows.append((k, "c", "approve", 0))
    return rows


def render(rows, head=HEAD):
    return head + "".join(line(*r) for r in rows)


def text_mutations(rng, rows):
    """(name, section) pairs; each mutation must break the proof for every round n of 2 or more."""
    sec = render(rows)
    lines = sec.splitlines(True)
    out = [
        ("deleted header", "".join(lines[1:])),
        ("deleted separator", lines[0] + "".join(lines[2:])),
        ("legacy header", "| Pass | Reviewer | Decision |\n|---|---|---|\n"
         + "".join(f"| {r[0]} | {r[1]} | {r[2]} |\n" for r in rows)),
        ("five columns", "| Round | Reviewer | Verdict | Cause | Held |\n|---|---|---|---|---|\n"
         + "".join(f"| {r[0]} | {r[1]} | {r[2]} | other | {0 if r[3] is None else r[3]} |\n" for r in rows)),
        ("extra column", "".join(x.rstrip("\n") + ("---|" if i == 1 else " X |") + "\n"
                                 for i, x in enumerate(lines))),
        ("missing column", "".join("|" + "|".join(x.rstrip("\n").split("|")[1:-2]) + "|\n" for x in lines)),
        ("duplicate heading", sec + "\n## Rounds\n" + HEAD),
        ("prose after the table", sec + "Both reviewers saw the cache defect.\n"),
        ("a pipe in prose", sec + "\nsee a | b\n"),
        ("columns in another order", "| Round | Verdict | Reviewer | Cause | Findings | Held | Refuted | "
         "Introduced / pre-existing | Fix design given | Date | Note |\n" + "".join(lines[1:])),
    ]
    if len(lines) > 3:
        cut = rng.randrange(3, len(lines))
        out.append(("blank line inside", "".join(lines[:cut]) + "\n" + "".join(lines[cut:])))
        out.append(("indented row", "".join(lines[:cut]) + " " + "".join(lines[cut:])))
        out.append(("quoted row", "".join(lines[:cut]) + "> " + "".join(lines[cut:])))
    if rows:
        i = rng.randrange(len(rows))
        k, who, v, held = rows[i]
        for name, bad in (("odd Held", line(k, who, v, rng.choice(["1.0", "1 (confirmed)", "-1", "one"]))),
                          ("odd verdict", line(k, who, rng.choice(["Approve", "pass", "", "REQUEST_CHANGES"]), held)),
                          ("odd round", line(rng.choice(["two", "0", "1.5", ""]), who, v, held)),
                          ("short row", f"| {k} | {who} | {v} |\n")):
            out.append((name, HEAD + "".join(line(*r) if j != i else bad for j, r in enumerate(rows))))
    return out


def model_mutations(rng, rows):
    """(name, rows) pairs: edits of the model that the oracle reads again."""
    out = [("as written", rows), ("empty table", [])]
    shuffled = list(rows)
    rng.shuffle(shuffled)
    out.append(("shuffled rows", shuffled))
    out.append(("keys out of order", sorted(rows, key=lambda r: -r[0])))
    if rows:
        k = rng.choice([r[0] for r in rows])
        out.append(("deleted round", [r for r in rows if r[0] != k]))
        out.append(("no_verdict round", [(r[0], r[1], "no_verdict", None) if r[0] == k else r for r in rows]))
        approves = [i for i, r in enumerate(rows) if r[2] == "approve"]
        if approves:
            i = rng.choice(approves)
            out.append(("empty Held on approve", [(r[0], r[1], r[2], None) if j == i else r for j, r in enumerate(rows)]))
        gone = rng.randrange(len(rows))
        out.append(("deleted row", [r for j, r in enumerate(rows) if j != gone]))
    return out


POLICIES = (pol("cheap"), pol("frontier"), pol("frontier", max_rounds=1))


def admit(k, policy):
    return fo_policy.round_check(k, policy) != "over"


class Differential(LedgerBase):
    """R5 (i) and (ii), seeded: admit(new) implies N <= cap or (proven and F < cap); admit by the
    reference rule (N <= cap) implies admit(new)."""

    def check(self, body, n, proven, fixes, where):
        k, why = fo_lessons.cap_round(body, n)
        self.assertEqual((k, why is None), (fixes + 1, True) if proven else (n, False), where)
        for p in POLICIES:
            cap = p["max_rounds"]
            new, ref = admit(k, p), n <= cap
            self.assertTrue(not new or ref or (proven and fixes < cap), f"{where} cap {cap}: admitted")
            self.assertTrue(not ref or new, f"{where} cap {cap}: stricter than the reference rule")

    def test_seeded(self):
        rng = random.Random(20261130)
        cases = 0
        for i in range(150):
            rows = model(rng, rng.randrange(0, 9))
            for name, mrows in model_mutations(rng, rows):
                body = note_text(render(mrows))
                for n in range(1, 10):
                    proven, fixes = oracle(mrows, n)
                    self.check(body, n, proven, fixes, f"model {i} {name} n={n}")
                    cases += 1
            for name, sec in text_mutations(rng, rows):
                body = note_text(sec)
                for n in range(2, 10):
                    self.check(body, n, False, None, f"model {i} {name} n={n}")
                    cases += 1
        self.assertGreater(cases, 20000)

    def test_never_stricter_through_the_cli(self):
        """A sample through run-round, one case for each N in 1..cap+3 (cap 3): the STOP comes
        exactly when the oracle says it must, and every N <= cap is admitted (ruling Y1)."""
        rng = random.Random(7)
        for n in range(1, 7):
            rows = model(rng, rng.randrange(2, 6))
            with self.subTest(n=n), Isolated() as iso:
                self.new_run(iso.home)
                put_section(self.note(iso.home), render(rows))
                proven, fixes = oracle(rows, n)
                over = (fixes + 1 if proven else n) > 3
                self.assertTrue(n > 3 or not over)  # K <= N: the reference rule admits it, so must the new one
                p = run_dbg(iso.home, "lessons", "run-round", RUN, "--round", str(n), "--reviewer", "z",
                            "--verdict", "approve", "--cause", "first_review" if n == 1 else "other", "--held", "0",
                            env={"FO_PROFILE": "cheap"})
                self.assertEqual(p.stderr.startswith("STOP: "), over, p.stdout + p.stderr)
                self.assertEqual(p.returncode, 1 if over else 0, p.stdout + p.stderr)

    def test_the_header_is_the_writer_header(self):
        self.assertEqual(list(fo_lessons.ROUND_COLS), HEADER)
        self.assertEqual(fo_lessons.ROUNDS_HEAD, HEAD)


# ---------- the final review's cases H1 to H7 ----------

class Base(LedgerBase):
    CHEAP = {"FO_PROFILE": "cheap"}

    def rr(self, home, n, verdict, cause=None, *extra, reviewer="codex", env=None):
        if cause is None:
            cause = "first_review" if n == 1 else ("fix_regression" if verdict == "request_changes" else "other")
        return run_dbg(home, "lessons", "run-round", RUN, "--round", str(n), "--reviewer", reviewer,
                       "--verdict", verdict, "--cause", cause, *extra, env=self.CHEAP if env is None else env)

    def stopped(self, p, n, cap, profile="cheap"):
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertTrue(p.stderr.startswith(f"STOP: round {n} is above the round cap {cap} (profile {profile})."),
                        p.stderr)
        self.assertEqual(events(p.stderr), [])

    def review(self, box, n, *extra):
        return box.run("--reviewers", "codex:gpt-6.1-sol", "--prompt", "x", "--run", RUN, "--round", str(n), *extra)

    def box_ledger(self, box, section):
        p = run_dbg(box.home, "lessons", "run-new", "--id", RUN, "--project", "demo", "--artefact", "code",
                    "--title", "t")
        self.assertEqual(p.returncode, 0, p.stderr)
        path = os.path.join(box.home, ".local", "share", "frontier-orchestration", "ledger", "runs", f"fo-run-{RUN}.md")
        if section is not None:
            put_section(path, section)
        return path


class FinalReviewCases(Base):
    def test_h1_missing_header_row(self):
        rows = "".join(f"| {n} | a | request_changes |\n" for n in (1, 2, 3))
        with Isolated() as iso:
            self.new_run(iso.home)
            put_section(self.note(iso.home), rows)
            before = home_tree(iso.home)
            p = self.rr(iso.home, 4, "request_changes")
            self.stopped(p, 4, 3)
            self.assertIn("does not prove the fix rounds", p.stderr)
            self.assertEqual(home_tree(iso.home), before)
        with ReviewBox(FO_PROFILE="cheap", FO_TELEMETRY_DEBUG="1") as box:
            self.box_ledger(box, rows)
            p = self.review(box, 4)
            self.stopped(p, 4, 3)
            self.assertFalse(box.ran())

    def test_h2_held_that_is_not_a_whole_number(self):
        for held in (("1", "1", "1.0"), ("1 (confirmed)",) * 3):
            with self.subTest(held=held), ReviewBox(FO_PROFILE="cheap") as box:
                self.box_ledger(box, HEAD + "".join(line(n, "codex", "approve", h) for n, h in enumerate(held, 1)))
                p = self.review(box, 4)
                self.stopped(p, 4, 3)
                self.assertFalse(box.ran())

    def test_h3_legacy_header_then_an_appended_row(self):
        legacy = "| Pass | Reviewer | Decision |\n|---|---|---|\n| 1 | a | request_changes |\n| 2 | a | request_changes |\n"
        with Isolated() as iso:
            self.new_run(iso.home)
            put_section(self.note(iso.home), legacy)
            p = self.rr(iso.home, 3, "request_changes")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("| Decision |", read_text(self.note(iso.home)))
            p = self.rr(iso.home, 4, "request_changes")
            self.stopped(p, 4, 3)
            self.assertIn(fo_policy.count_text(4, RUN, 4, "x", 3).split(" (")[0], p.stderr)

    def test_h4_verdict_fallback_from_another_column(self):
        table = ("| Round | Verdict | Note | Reviewer | Cause |\n|---|---|---|---|---|\n"
                 "| 1 | | approve | a | first_review |\n| 2 | | approve | a | fix_regression |\n"
                 "| 3 | | approve | a | fix_regression |\n")
        with ReviewBox(FO_PROFILE="cheap") as box:
            self.box_ledger(box, table)
            p = self.review(box, 4)
            self.stopped(p, 4, 3)
        _, rows = fo_lessons.parse_rows("## Rounds\n" + table)
        self.assertTrue(all(r["bad"] for r in rows))  # lint reads the empty verdict as malformed again

    def test_h5_rounds_recorded_out_of_order(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "request_changes").returncode, 0)
            before = home_tree(iso.home)
            p = self.rr(iso.home, 5, "request_changes")
            self.stopped(p, 5, 3)
            self.assertEqual(home_tree(iso.home), before)

    def test_h6_replace_of_an_old_fix_round_to_approve(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in (1, 2, 3):
                self.assertEqual(self.rr(iso.home, n, "request_changes").returncode, 0)
            self.stopped(self.rr(iso.home, 4, "request_changes"), 4, 3)
            before = home_tree(iso.home)
            p = self.rr(iso.home, 1, "approve", "first_review", "--held", "0", "--replace")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("round 1 was a fix round and a later round exists", p.stderr)
            self.assertIn("--over-cap", p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertEqual(home_tree(iso.home), before)
            self.stopped(self.rr(iso.home, 4, "request_changes"), 4, 3)

    def test_h7_readme_quick_start_order(self):
        text = read_text(os.path.join(ROOT, "README.md"))
        start = text.index("1. `FO doctor`")
        steps = text[start:text.index("Exit codes:", start)]
        self.assertLess(steps.index("lessons run-new"), steps.index("--run RUN"))
        triage = steps.index("FO triage <answer files> --round K")
        record = steps.index("FO lessons run-round RUN --round N", triage)
        self.assertLess(record, steps.index("before the next review", record))
        self.assertIn("--held", steps[record:record + 400])
        flat = " ".join(steps.split())
        self.assertIn(" ".join(SLOT_RULE.split()), flat)
        self.assertIn(" ".join(SLOT_RULE.split()),
                      " ".join(read_text(os.path.join(SKILL, "references", "pipeline.md")).split()))


SLOT_RULE = ("start a --scope fix round only while K is below the cap. When K equals the cap, that round "
             "is the final full-scope round, with the reviewer count of the route")


# ---------- the six inputs of the design review ----------

class DesignReviewInputs(Base):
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

    def test_d1_free_highest_round_correction_after_the_cap_drops(self):
        with Isolated() as iso:
            self.frontier_four(iso.home)
            before = home_tree(iso.home)
            p = self.rr(iso.home, 4, "approve", "other", "--held", "0", "--replace")
            self.stopped(p, 4, 3)
            self.assertEqual(home_tree(iso.home), before)

    def test_d2_empty_writer_table(self):
        with ReviewBox(FO_PROFILE="cheap") as box:
            self.box_ledger(box, None)
            p = self.review(box, 4)
            self.stopped(p, 4, 3)
            self.assertFalse(box.ran())
        with Isolated() as iso:
            self.new_run(iso.home)
            self.stopped(self.rr(iso.home, 4, "request_changes"), 4, 3)

    def test_d3_empty_held_on_approve_is_not_a_count(self):
        with Isolated() as iso:
            write_config(iso.home, {"version": 1, "policy": {"max_rounds": 2}})
            env = {}
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "request_changes", env=env).returncode, 0)
            self.assertEqual(self.rr(iso.home, 2, "approve", "fix_regression", env=env).returncode, 0)  # no --held
            p = self.rr(iso.home, 3, "approve", "other", "--held", "0", env=env)
            self.stopped(p, 3, 2, "frontier")
            self.assertIn("an approve row of round 2 has no Held number", p.stderr)
            self.assertEqual(self.rr(iso.home, 2, "approve", "fix_regression", "--held", "1", "--replace",
                                     env=env).returncode, 0)
            self.stopped(self.rr(iso.home, 3, "approve", "other", "--held", "0", env=env), 3, 2, "frontier")

    def test_d4_a_correction_that_changes_no_count(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "approve", "first_review", "--held", "0").returncode, 0)
            for n in (2, 3, 4):
                self.assertEqual(self.rr(iso.home, n, "request_changes").returncode, 0, n)
            p = self.rr(iso.home, 1, "approve", "first_review", "--replace", "--note", "corrected citation")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(self.notes_of(iso.home)[0], "corrected citation")

    def test_d5_a_stored_marker_still_authorizes_a_correction(self):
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

    def test_d6_header_with_five_of_the_columns(self):
        table = ("| Round | Reviewer | Verdict | Cause | Held |\n|---|---|---|---|---|\n"
                 + "".join(f"| {n} | a | approve | {'first_review' if n == 1 else 'other'} | 0 |\n" for n in (1, 2, 3)))
        with ReviewBox(FO_PROFILE="cheap") as box:
            self.box_ledger(box, table)
            self.stopped(self.review(box, 4), 4, 3)
            self.assertFalse(box.ran())


# ---------- ruling R4: replace ----------

class Replace(Base):
    def three(self, home):
        self.new_run(home)
        for n in (1, 2, 3):
            self.assertEqual(self.rr(home, n, "request_changes").returncode, 0)

    def test_the_highest_round_is_exempt_from_the_downgrade_check_only(self):
        with Isolated() as iso:
            self.three(iso.home)
            p = self.rr(iso.home, 3, "approve", "other", "--held", "0", "--replace")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_a_fresh_reason_authorizes_the_downgrade_and_is_stored(self):
        with Isolated() as iso:
            self.three(iso.home)
            p = self.rr(iso.home, 2, "approve", "other", "--held", "0", "--replace", "--over-cap", "owner: misfiled")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(self.notes_of(iso.home)[1], "[fo:over-cap] owner: misfiled")
            self.assertEqual([e["event"] for e in events(p.stderr)], ["fo_lessons"])

    def test_a_stored_marker_does_not_authorize_a_downgrade(self):
        with Isolated() as iso:
            self.three(iso.home)
            path = self.note(iso.home)
            text = read_text(path)
            row2 = [x for x in text.splitlines() if x.startswith("| 2 |")][0]
            with open(path, "w", encoding="utf-8") as f:
                f.write(text.replace(row2, row2[:-2] + "[fo:over-cap] earlier |"))
            before = home_tree(iso.home)
            p = self.rr(iso.home, 2, "approve", "other", "--held", "0", "--replace")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("round 2 was a fix round and a later round exists", p.stderr)
            self.assertTrue(p.stderr.rstrip().endswith("The round was not recorded."), p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertEqual(home_tree(iso.home), before)

    def test_a_replace_that_keeps_the_old_held_is_read_after_the_write(self):
        """The writer keeps the old Held cell when --held is not given: the check reads the result."""
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "approve", "first_review", "--held", "2").returncode, 0)
            self.assertEqual(self.rr(iso.home, 2, "approve", "other", "--held", "0").returncode, 0)
            p = self.rr(iso.home, 1, "approve", "first_review", "--replace", "--note", "x")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)  # Held 2 stays: still a fix round
            p = self.rr(iso.home, 1, "approve", "first_review", "--replace", "--held", "0")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("round 1 was a fix round", p.stderr)

    def test_an_unneeded_reason_on_a_replace_is_refused_under_the_lock(self):
        with Isolated() as iso:
            self.three(iso.home)
            before = home_tree(iso.home)
            p = self.rr(iso.home, 2, "request_changes", None, "--replace", "--note", "y", "--over-cap", "R")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("--over-cap is only for a round above the round cap 3", p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertEqual(home_tree(iso.home), before)


# ---------- a note that proves nothing ----------

class Unproven(Base):
    def test_one_line_names_k_equal_to_n(self):
        with ReviewBox(FO_PROFILE="cheap") as box:
            self.box_ledger(box, HEAD + line(1, "codex", "approve", None))
            p = self.review(box, 2)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            why = "an approve row of round 1 has no Held number"
            self.assertEqual(p.stderr.splitlines(), [fo_policy.count_text(2, RUN, 2, why, 3)])
            self.assertIn("pass triage --round 2", p.stderr)
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "approve", "first_review").returncode, 0)
            p = self.rr(iso.home, 2, "approve", "other", "--held", "0")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            lines = [x for x in p.stderr.splitlines() if not x.startswith("telemetry debug")]
            self.assertEqual(lines, [fo_policy.count_text(2, RUN, 2, "an approve row of round 1 has no Held number", 3)])

    def test_an_unreadable_note_is_not_refused_on_the_cap_path(self):
        """review --run: K = N and one line. run-round: the result of the reference build (a STOP
        above the cap; under it the old note error, ok=false)."""
        with ReviewBox(FO_PROFILE="cheap", FO_TELEMETRY_DEBUG="1") as box:
            path = self.box_ledger(box, None)
            text = read_text(path)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text[text.index("\n---\n") + 5:])
            p = self.review(box, 2)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("(the run note cannot be read)", p.stderr)
            self.stopped(self.review(box, 4), 4, 3)
        with Isolated() as iso:
            self.new_run(iso.home)
            path = self.note(iso.home)
            text = read_text(path)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text[text.index("\n---\n") + 5:])
            self.stopped(self.rr(iso.home, 4, "request_changes"), 4, 3)
            p = self.rr(iso.home, 2, "request_changes")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("Fix the note by hand", p.stderr)
            self.assertEqual([(e["event"], e["properties"]["ok"]) for e in events(p.stderr)], [("fo_lessons", False)])


# ---------- R3: 48 checks, each with --held 0 ----------

class FortyEightChecks(Base):
    def test_48_approve_rounds_with_held_0(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 50):
                cause = "first_review" if n == 1 else "final_approve" if n == 49 else "other"
                p = self.rr(iso.home, n, "approve", cause, "--held", "0")
                self.assertEqual(p.returncode, 0, f"round {n}: {p.stderr}")
                self.assertNotIn("over cap", p.stdout)
                self.assertNotIn("does not prove", p.stderr)


# ---------- texts ----------

class Texts(unittest.TestCase):
    def test_lessons_help_names_held_findings(self):
        from fo import HELP
        flat = " ".join(HELP["lessons"].split())
        self.assertIn("a request_changes row or a held finding", flat)
        self.assertIn("--held on every approve row", flat)

    def test_every_cap_text_states_the_proof_and_the_limit(self):
        for rel in (os.path.join(SKILL, "references", "ledger.md"), os.path.join(SKILL, "references", "pipeline.md"),
                    os.path.join(SKILL, "SKILL.md"), os.path.join(ROOT, "README.md"),
                    os.path.join(SKILL, "references", "providers.md"), os.path.join(ROOT, "docs", "providers.md")):
            with self.subTest(doc=rel):
                flat = " ".join(read_text(rel).split())
                self.assertIn("proves", flat)
                self.assertIn("--held", flat)
        flat = " ".join(read_text(os.path.join(SKILL, "references", "ledger.md")).split())
        self.assertIn("A missing row of a second reviewer cannot be seen", flat)


# ---------- the full review of round 4 (rulings P1 to P5, T1, D1) ----------

def whole_note(body: str) -> str:
    return f'---\nid: "{RUN}"\nproject: demo\n---\n{body}'


def clean_rows(*helds):
    """The writer's table with one approve row per round, Held as given (a str keeps its digits)."""
    return HEAD + "".join(line(k, "codex", "approve", h) for k, h in enumerate(helds, 1))


class Locked(Base):
    """A run-round that waits for the folder lock while the test changes the note."""

    def held_writer(self, home, argv, env, change):
        path = self.note(home)
        lock_path = os.path.join(os.path.dirname(os.path.dirname(path)), ".fo-lock")
        with open(lock_path, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            proc = subprocess.Popen([sys.executable, "-I", FO, "lessons", "run-round", RUN, *argv], cwd=home,
                                    env=clean_env(home, FO_PROFILE="cheap", FO_TELEMETRY_DEBUG="1", **env),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                time.sleep(1.5)
                self.assertIsNone(proc.poll(), "run-round did not wait for the folder lock")
                change(path)
                after = read_text(path)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
            out, err = proc.communicate(timeout=60)
        return proc.returncode, out, err, after


class HiddenTables(Base):
    """P1: a table inside a code fence or an HTML comment is not a table."""

    def hidden(self, opener, closer):
        return whole_note(f"\n# t\n\n{opener}\n## Rounds\n{clean_rows(0, 0, 0)}## Timing\n{closer}\n")

    def check(self, text):
        k, why = fo_lessons.cap_round(text[text.index("\n---\n") + 5:], 4)
        self.assertEqual(k, 4)
        self.assertIn("code fence or an HTML comment", why)
        with ReviewBox(FO_PROFILE="cheap", FO_TELEMETRY_DEBUG="1") as box:
            path = self.box_ledger(box, None)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            self.stopped(self.review(box, 4), 4, 3)
            self.assertFalse(box.ran())
        with Isolated() as iso:
            self.new_run(iso.home)
            with open(self.note(iso.home), "w", encoding="utf-8") as f:
                f.write(text)
            self.stopped(self.rr(iso.home, 4, "approve", "other", "--held", "0"), 4, 3)

    def test_p1_a_fenced_example_proves_nothing(self):
        self.check(self.hidden("```markdown", "```"))
        self.check(self.hidden("  ~~~~", "  ~~~~"))

    def test_p1_a_commented_out_table_proves_nothing(self):
        self.check(self.hidden("<!--", "-->"))

    def test_p1_a_real_table_after_the_fence_is_still_read_by_lint(self):
        body = note_text(clean_rows(0, 0, 0)).replace("# t\n", "# t\n\n```\nx\n```\n", 1)
        self.assertEqual(fo_lessons.cap_round(body, 4)[0], 4)
        self.assertEqual(sorted(fo_lessons.counted_rounds(body)[0]), [1, 2, 3])
        self.assertEqual(fo_lessons.cap_round(note_text(clean_rows(0, 0, 0)), 4), (1, None))


class HeldDigits(Base):
    """P2: Held is plain digits of any length, read as zero or not zero."""

    def test_p2_held_digits_of_any_length_in_the_proof(self):
        for helds, k in ((("00000000", 0, 0), 1), (("1000000", 0, 0), 2), (("9" * 5000, "0" * 5000, 0), 2)):
            with self.subTest(held=helds[0][:12]):
                self.assertEqual(fo_lessons.cap_round(note_text(clean_rows(*helds)), 4), (k, None))
        with ReviewBox(FO_PROFILE="cheap") as box:
            self.box_ledger(box, clean_rows("00000000", 0, 0))
            p = self.review(box, 4)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertTrue(box.ran())

    def test_p2_zero_to_zero_is_no_downgrade(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            put_section(self.note(iso.home), clean_rows("00000000", 0))
            p = self.rr(iso.home, 1, "approve", "first_review", "--held", "0", "--replace")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(fo_lessons.zero_cell("00000000") and fo_lessons.zero_cell("0"))
        self.assertFalse(fo_lessons.zero_cell("") or fo_lessons.zero_cell("0x") or fo_lessons.zero_cell("10"))


class UnreadableNotes(Locked):
    """P3: any error while the note is read for the cap is "not proven", K = N."""

    def test_p3_a_note_that_breaks_under_the_lock_is_a_cap_stop(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in (1, 2, 3):
                self.assertEqual(self.rr(iso.home, n, "approve", None, "--held", "0").returncode, 0)

            def unframe(path):
                text = read_text(path)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text[text.index("\n---\n") + 5:])
            code, out, err, after = self.held_writer(
                iso.home, ["--round", "4", "--reviewer", "codex", "--verdict", "request_changes", "--cause",
                           "fix_regression"], {}, unframe)
            self.assertEqual(code, 1, out + err)
            self.assertTrue(err.startswith("STOP: round 4 is above the round cap 3 (profile cheap)."), err)
            self.assertIn("(the run note cannot be read)", err)
            self.assertTrue(err.rstrip().endswith("The round was not recorded."), err)
            self.assertEqual(events(err), [])
            self.assertEqual(read_text(self.note(iso.home)), after)

    def test_p3_an_unneeded_reason_on_an_unreadable_note_sends_nothing(self):
        """The reference build refused --over-cap under the cap before the lock (no event); an
        unreadable note must not turn that refusal into the note error (ok=false)."""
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

    def test_p3_a_value_error_in_the_frontmatter_falls_back_to_n(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            root = os.path.dirname(os.path.dirname(self.note(iso.home)))
            fo_lessons.configure(root, os.path.join(root, "log.md"))
            with mock.patch.object(fo_lessons, "read_note", side_effect=ValueError("digits")):
                self.assertEqual(fo_lessons.cap_round_of(RUN, 1), (1, "the run note cannot be read"))
                self.assertEqual(fo_lessons.cap_round_of(RUN, 5), (5, "the run note cannot be read"))
        if not hasattr(sys, "get_int_max_str_digits"):
            return  # this Python reads any number of digits: no ValueError to test through the CLI
        with ReviewBox(FO_PROFILE="cheap", FO_TELEMETRY_DEBUG="1") as box:
            path = self.box_ledger(box, None)
            text = read_text(path)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text.replace("---\n", "---\nserial: " + "7" * 5000 + "\n", 1))
            p = self.review(box, 1)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("(the run note cannot be read)", p.stderr)
            self.assertTrue(box.ran())
            self.stopped(self.review(box, 4), 4, 3)
            before = read_text(path)
            self.stopped(self.rr(box.home, 4, "request_changes"), 4, 3)
            p = self.rr(box.home, 2, "request_changes")  # K = N admits it: the failure of the reference build
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("ValueError", p.stderr)
            self.assertEqual(read_text(path), before)


class Notices(Locked):
    """P4: the fallback notice is best effort, and it names the snapshot that decided."""

    def test_p4_a_broken_stderr_does_not_stop_an_admitted_round(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "approve", "first_review").returncode, 0)  # no --held
            r, w = os.pipe()
            os.close(r)
            try:
                p = subprocess.run([sys.executable, "-I", FO, "lessons", "run-round", RUN, "--round", "2",
                                    "--reviewer", "codex", "--verdict", "approve", "--cause", "other", "--held", "0"],
                                   cwd=iso.home, env=clean_env(iso.home), stdout=subprocess.PIPE, stderr=w,
                                   text=True, timeout=60)
            finally:
                os.close(w)
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertIn("| 2 | codex | approve | other |", read_text(self.note(iso.home)))
        with ReviewBox(FO_PROFILE="cheap") as box:
            self.box_ledger(box, clean_rows(None))
            r, w = os.pipe()
            os.close(r)
            try:
                p = subprocess.run([sys.executable, "-I", FO, "review", "--reviewers", "codex:gpt-6.1-sol", "--prompt",
                                    "x", "--run", RUN, "--round", "2"], cwd=box.home, env=box.env,
                                   stdout=subprocess.PIPE, stderr=w, text=True, timeout=120)
            finally:
                os.close(w)
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertTrue(box.ran())

    def writer3(self, home, change):
        return self.held_writer(home, ["--round", "3", "--reviewer", "codex", "--verdict", "approve", "--cause",
                                       "other", "--held", "0"], {}, change)

    def test_p4_the_notice_names_the_locked_snapshot(self):
        why = "round 2 has no row with the verdict approve or request_changes"
        with Isolated() as iso:  # proven before the lock, not proven under it: the notice is printed
            self.new_run(iso.home)
            put_section(self.note(iso.home), clean_rows(0, 0))
            code, out, err, _ = self.writer3(iso.home, lambda path: put_section(
                path, HEAD + line(1, "codex", "approve", 0) + line(2, "codex", "no_verdict", None, "no_verdict")))
            self.assertEqual(code, 0, out + err)
            lines = [x for x in err.splitlines() if not x.startswith("telemetry debug")]
            self.assertEqual(lines, [fo_policy.count_text(3, RUN, 3, why, 3)])
        with Isolated() as iso:  # not proven before the lock, proven under it: no notice
            self.new_run(iso.home)
            put_section(self.note(iso.home), HEAD + line(1, "codex", "approve", 0)
                        + line(2, "codex", "no_verdict", None, "no_verdict"))
            code, out, err, _ = self.writer3(iso.home, lambda path: put_section(path, clean_rows(0, 0)))
            self.assertEqual(code, 0, out + err)
            self.assertNotIn("does not prove", err)


class RoundsReport(Base):
    """P5: lessons rounds uses the proof decision of the cap, once per note."""

    def test_p5_the_report_and_the_cap_agree_on_a_note_without_frontmatter(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in (1, 2, 3, 4):
                self.assertEqual(self.rr(iso.home, n, "approve", None, "--held", "0").returncode, 0)
            p = run_dbg(iso.home, "lessons", "rounds", "--json", env=self.CHEAP)
            self.assertEqual(json.loads(p.stdout)["rounds_over_cap"], 0)
            path = self.note(iso.home)
            text = read_text(path)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text[text.index("\n---\n") + 5:])
            p = run_dbg(iso.home, "lessons", "rounds", "--json", env=self.CHEAP)
            self.assertEqual((json.loads(p.stdout)["rounds_over_cap"], json.loads(p.stdout)["runs_over_cap"]), (1, 1))
            self.stopped(self.rr(iso.home, 4, "approve", None, "--held", "0", "--replace"), 4, 3)

    def test_p5_one_proof_per_note(self):
        text = whole_note(note_text(clean_rows(*([0] * 2000))))
        calls = []
        real = fo_lessons.proven_table

        def counted(body):
            calls.append(1)
            return real(body)
        with mock.patch.object(fo_lessons, "proven_table", counted):
            s = fo_lessons.round_summary([text], [RUN], None, 3)
        self.assertEqual(len(calls), 1)
        self.assertEqual((s["rounds"], s["rounds_over_cap"]), (2000, 0))


class RefusalsWithAMissingLog(Base):
    """T1: every refusal that depends only on the arguments and the note comes before the vault
    check, so none of them sends an event when the external log is missing."""

    def test_t1_no_refusal_sends_an_event(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in (1, 2, 3):
                self.assertEqual(self.rr(iso.home, n, "request_changes").returncode, 0)
            gone = {**self.CHEAP, "FO_LEDGER_LOG": os.path.join(iso.home, "elsewhere", "log.md")}
            for name, args, text in (
                    ("cap stop, no reason", (4, "request_changes"), "STOP: round 4"),
                    ("unneeded --over-cap on a replace", (2, "request_changes", None, "--replace", "--over-cap", "R"),
                     "--over-cap is only for a round above the round cap 3"),
                    ("downgrade with no reason", (1, "approve", "first_review", "--held", "0", "--replace"),
                     "round 1 was a fix round and a later round exists")):
                with self.subTest(refusal=name):
                    before = home_tree(iso.home)
                    p = self.rr(iso.home, *args, env=gone)
                    self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                    self.assertIn(text, p.stderr)
                    self.assertEqual(events(p.stderr), [])
                    self.assertEqual(home_tree(iso.home), before)
            p = self.rr(iso.home, 3, "request_changes", None, "--replace", env=gone)  # admitted: ok=false
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("missing", p.stderr)
            self.assertEqual([(e["event"], e["properties"]["ok"]) for e in events(p.stderr)], [("fo_lessons", False)])

    def test_t1_the_unneeded_reason_of_one_check(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "approve", "first_review", "--held", "0").returncode, 0)
            gone = {**self.CHEAP, "FO_LEDGER_LOG": os.path.join(iso.home, "elsewhere", "log.md")}
            p = self.rr(iso.home, 1, "approve", "first_review", "--held", "0", "--replace", "--over-cap", "unneeded",
                        env=gone)
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertEqual(events(p.stderr), [])


class DowngradeGuard(Base):
    """D1: a later round is read tolerantly and on the safe side."""

    def test_d1_a_blank_line_hides_no_later_round(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            put_section(self.note(iso.home), HEAD + line(1, "codex", "request_changes", None, "first_review") + "\n"
                        + line(2, "codex", "request_changes", None, "fix_regression"))
            before = home_tree(iso.home)
            p = self.rr(iso.home, 1, "approve", "first_review", "--held", "0", "--replace")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("round 1 was a fix round and a later round exists", p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertEqual(home_tree(iso.home), before)

    def test_d1_every_table_like_line_after_the_heading_counts(self):
        base = "## Rounds\n" + HEAD + line(1, "codex", "request_changes", None, "first_review")
        for tail in ("\n| 2 | x |\n", "\ntext\n| 00000002 | x |\n", "\n## Timing\n  | 2 | x |\n", "\n> | 10000 | x |\n",
                     "\n| " + "9" * 5000 + " |\n"):
            with self.subTest(tail=tail[:20]):
                self.assertTrue(fo_lessons.later_round(base + tail, 1))
        for tail in ("", "\n| 1 | x |\n", "\n| 00 | x |\n", "\n| two | x |\n", "\n2 | x\n"):
            with self.subTest(tail=tail):
                self.assertFalse(fo_lessons.later_round(base + tail, 1))
        self.assertTrue(fo_lessons.later_round("no heading", 1))


if __name__ == "__main__":
    unittest.main()
