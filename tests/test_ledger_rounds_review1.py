"""Review 1 of round causes: one cause per round, shares over recorded rounds only, no duplicate
rows, the new causes, the introduced and fix-design cells, a Date per row for the week window,
and the per-reviewer counts of the week review."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import unittest

from helpers import ROOT, Isolated, read_text, run_fo

import fo_lessons

RUN = "2026-11-20-demo-cache"
TODAY = dt.date.today().isoformat()


def ledger(home: str) -> str:
    return os.path.join(home, ".local", "share", "frontier-orchestration", "ledger")


def note_path(home: str, run: str = RUN) -> str:
    return os.path.join(ledger(home), "runs", f"fo-run-{run}.md")


def write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def table(text: str) -> tuple:
    """(header cells, [row cell dicts]) of the Rounds table."""
    sec = re.search(r"(?ms)^## Rounds\n(.*?)(?=^## |\Z)", text).group(1)
    lines = [line for line in sec.splitlines() if line.startswith("|")]
    cells = lambda line: [c.strip() for c in line.strip().strip("|").split("|")]  # noqa: E731
    head = cells(lines[0])
    return head, [dict(zip(head, cells(line))) for line in lines[2:]]


def row_line(head: list, **values) -> str:
    """One table line under the given header. Keys use _ for space and / (see key())."""
    return "| " + " | ".join(values.get(key(h), "") for h in head) + " |"


def key(h: str) -> str:
    return re.sub(r"[^a-z]+", "_", h.lower()).strip("_")


def add_rows(path: str, *lines: str) -> None:
    """Put hand lines at the end of the Rounds table."""
    text = read_text(path)
    head, rows = table(text)
    sec = re.search(r"(?ms)^## Rounds\n(.*?)(?=^## |\Z)", text)
    body = sec.group(1)
    last = [m.end() for m in re.finditer(r"(?m)^\|.*\n", body)][-1]
    body = body[:last] + "".join(line + "\n" for line in lines) + body[last:]
    write(path, text[:sec.start(1)] + body + text[sec.end(1):])


class Base(unittest.TestCase):
    def fo(self, home, *args, **kw):
        return run_fo(home, "lessons", *args, **kw)

    def new_run(self, home, run=RUN):
        p = self.fo(home, "run-new", "--id", run, "--project", "demo", "--artefact", "code", "--title", "t")
        self.assertEqual(p.returncode, 0, p.stderr)

    def rr(self, home, n, reviewer, verdict, cause, *extra, run=RUN):
        return self.fo(home, "run-round", run, "--round", str(n), "--reviewer", reviewer, "--verdict", verdict,
                       "--cause", cause, *extra)

    def ok(self, home, *a, **kw):
        p = self.rr(home, *a, **kw)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def refused(self, home, message, *a, **kw):
        path = note_path(home, kw.get("run", RUN))
        before = read_text(path)
        p = self.rr(home, *a, **kw)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(message, p.stderr)
        self.assertEqual(p.stdout, "")
        self.assertEqual(read_text(path), before, "a refused call changed the note")
        return p


# ---------- finding 1: hand rows next to run-round rows ----------

class HandRowAndRunRound(Base):
    def test_summary_counts_one_row_when_a_hand_row_and_a_run_round_row_share_round_and_reviewer(self):
        head = list(fo_lessons.ROUND_COLS)
        body = ("## Rounds\n| " + " | ".join(head) + " |\n" + "|---" * len(head) + "|\n"
                + row_line(head, round="1", reviewer="codex:gpt-6.1-sol", verdict="request_changes",
                           cause="first_review") + "\n"
                + row_line(head, round="2", reviewer="codex:gpt-6.1-sol", verdict="request_changes",
                           findings="1", held="1", introduced_pre_existing="1 / 0") + "\n"
                + row_line(head, round="2", reviewer="codex:gpt-6.1-sol", verdict="request_changes",
                           cause="fix_regression") + "\n")
        s = fo_lessons.round_summary([body])
        self.assertEqual((s["rounds"], s["rows"], s["avoidable_rounds"], s["unrecorded_rounds"]), (2, 2, 1, 0))
        # The same when the hand row comes after the run-round row.
        lines = body.splitlines()
        body2 = "\n".join(lines[:4] + [lines[5], lines[4]]) + "\n"
        s = fo_lessons.round_summary([body2])
        self.assertEqual((s["rounds"], s["rows"], s["avoidable_rounds"], s["unrecorded_rows"]), (2, 2, 1, 0))

    def test_run_round_refuses_a_row_next_to_a_hand_row_and_replace_merges_it(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "codex", "request_changes", "first_review")
            path = note_path(iso.home)
            head, _ = table(read_text(path))
            add_rows(path, row_line(head, round="2", reviewer="codex", verdict="REQUEST_CHANGES", findings="2",
                                    held="1", refuted="1", introduced_pre_existing="1 / 0", fix_design_given="yes"))
            p = self.refused(iso.home, "--replace", 2, "codex", "request_changes", "fix_regression")
            self.assertIn("round 2 already has a row for this reviewer", p.stderr)
            self.ok(iso.home, 2, "codex", "request_changes", "fix_regression", "--replace")
            _, rows = table(read_text(path))
            self.assertEqual(len(rows), 2)
            r = rows[1]
            self.assertEqual((r["Verdict"], r["Cause"], r["Findings"], r["Introduced / pre-existing"],
                              r["Fix design given"], r["Date"]),
                             ("request_changes", "fix_regression", "2", "1 / 0", "yes", TODAY))
            self.assertEqual(self.fo(iso.home, "lint").returncode, 0)

    def test_lint_reports_a_hand_row_and_a_run_round_row_for_one_reviewer(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "codex", "request_changes", "first_review")
            path = note_path(iso.home)
            head, _ = table(read_text(path))
            add_rows(path, row_line(head, round="1", reviewer="codex", verdict="request_changes"))
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 1, p.stdout)
            self.assertIn("round 1 has more than one row for one reviewer", p.stdout)

    def test_skill_and_hub_say_rows_go_only_through_run_round(self):
        skill = read_text(os.path.join(ROOT, "skills", "frontier-orchestration", "SKILL.md"))
        self.assertNotIn("Fill the rounds table", skill)
        for text in (skill, fo_lessons.HUB):
            self.assertIn("Do not add round rows by hand", " ".join(text.split()))


# ---------- finding 2: the shares count recorded rounds only ----------

class SharesOverRecorded(Base):
    def make(self, home):
        self.new_run(home, "2026-11-18-demo-old")
        path = note_path(home, "2026-11-18-demo-old")
        head, _ = table(read_text(path))
        add_rows(path, *(row_line(head, round=str(n), reviewer="m", verdict="APPROVE") for n in (1, 2, 3)))
        self.new_run(home)
        self.ok(home, 1, "codex", "request_changes", "first_review")
        self.ok(home, 2, "codex", "request_changes", "fix_regression")

    def test_text_and_json_shares_leave_out_rounds_with_no_cause(self):
        with Isolated() as iso:
            self.make(iso.home)
            out = self.fo(iso.home, "rounds").stdout
            self.assertIn("avoidable rounds: 1 of 2 recorded (50%); 3 rounds with no cause not counted\n", out)
            self.assertIn("avoidable rows: 1 of 2 recorded (50%); 3 rows with no cause not counted\n", out)
            d = json.loads(self.fo(iso.home, "rounds", "--json").stdout)
            self.assertEqual((d["recorded_rounds"], d["unrecorded_rounds"]), (2, 3))
            self.assertEqual((d["recorded_rows"], d["unrecorded_rows"]), (2, 3))
            self.assertEqual(d["avoidable_round_share"], 0.5)
            self.assertEqual(d["avoidable_row_share"], 0.5)
            close = self.fo(iso.home, "run-close", "2026-11-18-demo-old").stdout
            self.assertIn("avoidable rounds: 0 of 0 recorded; 3 rounds with no cause not counted\n", close)

    def test_no_recorded_round_gives_no_share(self):
        with Isolated() as iso:
            self.new_run(iso.home, "2026-11-18-demo-old")
            path = note_path(iso.home, "2026-11-18-demo-old")
            head, _ = table(read_text(path))
            add_rows(path, row_line(head, round="1", reviewer="m", verdict="APPROVE"))
            d = json.loads(self.fo(iso.home, "rounds", "--json").stdout)
            self.assertIsNone(d["avoidable_round_share"])
            self.assertIsNone(d["avoidable_row_share"])


# ---------- finding 3: one cause per round ----------

class OneCausePerRound(Base):
    def test_approving_reviewer_in_a_fix_regression_round_gets_the_round_cause(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "a", "request_changes", "first_review")
            self.ok(iso.home, 1, "b", "approve", "first_review")
            self.ok(iso.home, 2, "a", "request_changes", "fix_regression")
            p = self.refused(iso.home, "round 2 has cause fix_regression", 2, "b", "approve", "final_approve")
            self.assertIn("The cause belongs to the round", p.stderr)
            self.ok(iso.home, 2, "b", "approve", "fix_regression")
            self.ok(iso.home, 3, "a", "approve", "final_approve")
            self.ok(iso.home, 3, "b", "approve", "final_approve")
            out = self.fo(iso.home, "run-close", RUN).stdout
            self.assertIn("avoidable rounds: 1 of 3 recorded (33%)\n", out)

    def test_replace_changes_the_cause_of_the_whole_round(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "a", "request_changes", "first_review")
            self.ok(iso.home, 2, "a", "request_changes", "fix_regression")
            self.ok(iso.home, 2, "b", "approve", "fix_regression")
            p = self.ok(iso.home, 2, "a", "request_changes", "original_defect", "--replace")
            self.assertIn("round 2 cause is now original_defect on 2 rows", p.stdout)
            _, rows = table(read_text(note_path(iso.home)))
            self.assertEqual([r["Cause"] for r in rows], ["first_review", "original_defect", "original_defect"])

    def test_final_approve_needs_every_row_of_the_round_to_approve(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "a", "request_changes", "first_review")
            self.ok(iso.home, 2, "a", "request_changes", "fix_regression")
            self.ok(iso.home, 2, "b", "approve", "fix_regression")
            # --replace would move the whole round to final_approve while a still asks for changes.
            self.refused(iso.home, "--cause final_approve needs every row of round 2 to approve",
                         2, "b", "approve", "final_approve", "--replace")

    def test_lint_reports_a_round_with_two_causes(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "a", "request_changes", "first_review")
            self.ok(iso.home, 2, "a", "request_changes", "fix_regression")
            path = note_path(iso.home)
            head, _ = table(read_text(path))
            add_rows(path, row_line(head, round="2", reviewer="b", verdict="approve", cause="final_approve"))
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 1, p.stdout)
            self.assertIn("round 2 has more than one cause", p.stdout)
            s = fo_lessons.round_summary([read_text(path)])
            self.assertEqual(s["avoidable_rounds"], 0, "a mixed round is avoidable only when every cause is")
            self.assertEqual(s["rounds_per_cause"]["mixed"], 1)


# ---------- finding 4: causes that fit every common round ----------

class CauseList(Base):
    def test_causes_and_avoidable_set(self):
        self.assertEqual(list(fo_lessons.CAUSES), [
            "first_review", "fix_regression", "incomplete_fix", "same_class", "original_defect", "old_debt",
            "refuted_only", "reviewer_disagreement", "packet_error", "no_verdict", "final_approve", "other"])
        self.assertEqual(list(fo_lessons.AVOIDABLE),
                         ["fix_regression", "incomplete_fix", "same_class", "packet_error", "no_verdict"])
        self.assertEqual(fo_lessons.CAUSE_HELP["first_review"], "round 1 of the run, even when it approves")
        self.assertNotIn("no_verdict_rerun", fo_lessons.CAUSES)

    def test_round_one_is_first_review_and_only_round_one(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.refused(iso.home, "--round 1 needs --cause first_review", 1, "a", "approve", "final_approve")
            self.refused(iso.home, "--round 1 needs --cause first_review", 1, "a", "request_changes", "fix_regression")
            self.refused(iso.home, "--cause first_review is only for --round 1", 2, "a", "approve", "first_review")

    def test_no_verdict_row_and_rerun_in_the_same_round(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.refused(iso.home, "--verdict no_verdict needs --cause no_verdict", 1, "a", "no_verdict", "first_review")
            self.refused(iso.home, "--cause no_verdict needs --verdict no_verdict", 2, "a", "approve", "no_verdict")
            self.ok(iso.home, 1, "a", "request_changes", "first_review")
            self.ok(iso.home, 2, "a", "no_verdict", "no_verdict")
            self.ok(iso.home, 2, "a", "request_changes", "original_defect")  # the rerun: same round number
            self.refused(iso.home, "round 2 already has a row for this reviewer", 2, "a", "approve", "original_defect")
            s = fo_lessons.round_summary([read_text(note_path(iso.home))])
            self.assertEqual((s["rounds"], s["rows"], s["avoidable_rounds"], s["avoidable_rows"]), (2, 3, 0, 1))
            self.assertEqual(s["rounds_per_cause"]["original_defect"], 1)
            self.assertEqual(s["rows_per_cause"]["no_verdict"], 1)

    def test_round_with_only_no_verdict_rows_is_avoidable(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "a", "request_changes", "first_review")
            self.ok(iso.home, 2, "a", "no_verdict", "no_verdict")
            s = fo_lessons.round_summary([read_text(note_path(iso.home))])
            self.assertEqual((s["avoidable_rounds"], s["rounds_per_cause"]["no_verdict"]), (1, 1))

    def test_refuted_only_needs_held_zero(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "a", "request_changes", "first_review")
            self.refused(iso.home, "--cause refuted_only needs --held 0", 2, "a", "request_changes", "refuted_only",
                         "--findings", "2", "--held", "1")
            self.ok(iso.home, 2, "a", "request_changes", "refuted_only", "--findings", "2", "--held", "0",
                    "--refuted", "2")

    def test_no_round_follows_final_approve(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "a", "request_changes", "first_review")
            self.ok(iso.home, 2, "a", "approve", "final_approve", "--findings", "4")
            p = self.refused(iso.home, "round 2 has cause final_approve, so no round can follow it",
                             3, "a", "approve", "final_approve")
            self.assertIn("--replace", p.stderr)
            self.ok(iso.home, 2, "a", "approve", "original_defect", "--replace")
            self.ok(iso.home, 3, "a", "approve", "final_approve")
            self.refused(iso.home, "a later round exists", 2, "a", "approve", "final_approve", "--replace")

    def test_lint_checks_the_round_rules_on_hand_edits(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "a", "request_changes", "first_review")
            path = note_path(iso.home)
            head, _ = table(read_text(path))
            add_rows(path,
                     row_line(head, round="2", reviewer="a", verdict="approve", cause="first_review"),
                     row_line(head, round="3", reviewer="a", verdict="approve", cause="no_verdict"),
                     row_line(head, round="4", reviewer="a", verdict="request_changes", cause="refuted_only", held="1"),
                     row_line(head, round="5", reviewer="a", verdict="APPROVE", cause="other"))
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 1, p.stdout)
            for why in ("cause first_review is only for round 1", "cause no_verdict needs verdict no_verdict",
                        "cause refuted_only needs held 0", "verdict is not one of"):
                self.assertIn(why, p.stdout)


# ---------- finding 5: introduced / pre-existing and fix design ----------

class IntroducedAndFixDesign(Base):
    def test_cells_are_written(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "a", "request_changes", "first_review", "--findings", "3", "--held", "3",
                    "--introduced", "2", "--preexisting", "1", "--fix-design", "yes")
            _, rows = table(read_text(note_path(iso.home)))
            self.assertEqual((rows[0]["Introduced / pre-existing"], rows[0]["Fix design given"]), ("2 / 1", "yes"))

    def test_bad_values_are_refused(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            base = (1, "a", "request_changes", "first_review")
            self.refused(iso.home, "--introduced and --preexisting go together", *base, "--introduced", "1")
            self.refused(iso.home, "--introduced must be a whole number of 0 or more", *base,
                         "--introduced", "x", "--preexisting", "0")
            self.refused(iso.home, "--introduced plus --preexisting is more than --findings", *base,
                         "--findings", "1", "--introduced", "1", "--preexisting", "1")
            p = self.rr(iso.home, *base, "--fix-design", "maybe")
            self.assertEqual(p.returncode, 2, p.stderr)


# ---------- finding 6: no duplicate row on a retry ----------

class NoDuplicate(Base):
    def test_a_repeated_call_is_refused_and_replace_keeps_one_row(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "a", "request_changes", "first_review")
            self.ok(iso.home, 2, "codex:gpt-6-astra", "request_changes", "fix_regression", "--findings", "1")
            self.refused(iso.home, "round 2 already has a row for this reviewer",
                         2, "codex:gpt-6-astra", "request_changes", "fix_regression", "--findings", "1")
            self.ok(iso.home, 2, "codex:gpt-6-astra", "request_changes", "fix_regression", "--findings", "2",
                    "--replace")
            _, rows = table(read_text(note_path(iso.home)))
            self.assertEqual([(r["Round"], r["Findings"]) for r in rows], [("1", ""), ("2", "2")])

    def test_replace_without_a_row_is_refused(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.refused(iso.home, "round 1 has no row for this reviewer to replace",
                         1, "a", "approve", "first_review", "--replace")

    def test_counts_and_lint_see_a_duplicate_made_by_hand(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "a", "request_changes", "first_review")
            self.ok(iso.home, 2, "a", "request_changes", "fix_regression")
            path = note_path(iso.home)
            head, _ = table(read_text(path))
            add_rows(path, row_line(head, round="2", reviewer="a", verdict="request_changes", cause="fix_regression"))
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 1, p.stdout)
            self.assertIn("round 2 has more than one row for one reviewer", p.stdout)
            out = self.fo(iso.home, "run-close", RUN).stdout
            self.assertIn("rounds: 2 (2 rows)\n", out)


# ---------- finding 7: a Date per row for the week window ----------

class DateWindow(Base):
    def test_run_round_writes_the_date(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "a", "approve", "first_review")
            head, rows = table(read_text(note_path(iso.home)))
            self.assertIn("Date", head)
            self.assertEqual(rows[0]["Date"], TODAY)

    def test_since_uses_the_row_date_and_falls_back_to_the_run_id(self):
        with Isolated() as iso:
            self.new_run(iso.home, "2026-11-01-demo-long")  # started before the window
            path = note_path(iso.home, "2026-11-01-demo-long")
            head, _ = table(read_text(path))
            add_rows(path,
                     row_line(head, round="1", reviewer="a", verdict="request_changes", cause="first_review",
                              date="2026-11-02"),
                     row_line(head, round="2", reviewer="a", verdict="request_changes", cause="fix_regression",
                              date="2026-11-19"),
                     row_line(head, round="3", reviewer="a", verdict="APPROVE"))  # no date: the run id date
            self.new_run(iso.home, "2026-11-18-demo-hand")
            path = note_path(iso.home, "2026-11-18-demo-hand")
            add_rows(path, row_line(head, round="1", reviewer="m", verdict="APPROVE"))
            d = json.loads(self.fo(iso.home, "rounds", "--since", "2026-11-13", "--json").stdout)
            self.assertEqual((d["run_notes"], d["rounds"], d["recorded_rounds"], d["avoidable_rounds"]), (2, 2, 1, 1))
            self.assertEqual(sorted(r["run"] for r in d["top_runs"]), ["2026-11-01-demo-long", "2026-11-18-demo-hand"])

    def test_lint_reports_a_bad_date_on_a_recorded_row(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            path = note_path(iso.home)
            head, _ = table(read_text(path))
            add_rows(path, row_line(head, round="1", reviewer="a", verdict="approve", cause="first_review",
                                    date="19 Nov"))
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 1, p.stdout)
            self.assertIn("date is not a day YYYY-MM-DD", p.stdout)


# ---------- finding 8: per-reviewer counts in the week review ----------

class PerReviewer(Base):
    def test_text_and_json_have_reviewer_and_verdict_counts(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "codex:sol", "request_changes", "first_review", "--findings", "3", "--held", "2",
                    "--refuted", "1")
            self.ok(iso.home, 1, "gemini-3", "approve", "first_review", "--findings", "0")
            self.ok(iso.home, 2, "codex:sol", "request_changes", "fix_regression", "--findings", "1", "--held", "1")
            self.ok(iso.home, 2, "gemini-3", "no_verdict", "no_verdict")
            d = json.loads(self.fo(iso.home, "rounds", "--json").stdout)
            self.assertEqual(d["verdicts"], {"approve": 1, "request_changes": 2, "no_verdict": 1})
            by = {r["reviewer"]: r for r in d["reviewers"]}
            self.assertEqual(by["codex:sol"], {
                "reviewer": "codex:sol", "rows": 2, "avoidable_rows": 1, "findings": 4, "held": 3, "refuted": 1,
                "refuted_share": 0.25, "verdicts": {"approve": 0, "request_changes": 2, "no_verdict": 0}})
            self.assertEqual((by["gemini-3"]["rows"], by["gemini-3"]["avoidable_rows"],
                              by["gemini-3"]["refuted_share"]), (2, 1, None))
            out = self.fo(iso.home, "rounds").stdout
            self.assertIn("verdicts (recorded rows): approve 1, request_changes 2, no_verdict 1\n", out)
            self.assertIn("per reviewer (recorded rows):\n", out)
            self.assertIn("  codex:sol: 2 rows (1 avoidable); findings 4, held 3, refuted 1 (25%); "
                          "approve 0, request_changes 2, no_verdict 0\n", out)

    def test_control_characters_in_a_reviewer_are_not_printed(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.ok(iso.home, 1, "evil\x1b[31m", "approve", "first_review")
            out = self.fo(iso.home, "rounds").stdout
            self.assertNotIn("\x1b", out)


if __name__ == "__main__":
    unittest.main()
