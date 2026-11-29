"""The round cap counts fix rounds, not checks (Gate A).

A fix round is an earlier round of the same run note with at least one counted request_changes
row or a row with a held finding (ruling A1). `lessons run-round`, `lessons rounds` and `review --run` count the same number from the run
note; `review --round N` without `--run` keeps the driver's own count. A cap input that cannot be
read or trusted (a missing or unreadable note, broken frontmatter, any malformed round row) is
refused before any write, child or event; so is a Rounds section with a line that holds a "|"
outside the table (ruling A2). Vendor CLIs are fake shell scripts; no test calls a
real vendor.
"""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import re
import subprocess
import sys
import time
import unittest

from helpers import FO, SKILL, Isolated, clean_env, read_text, run_fo
from test_policy import RUN, LedgerBase, ReviewBox, events, pol, run_dbg, write_config
from test_policy_review2 import home_tree

import fo_lessons
import fo_policy
import fo_review

DAY = "2026-11-20"
RULE = ("The round cap counts fix rounds: the earlier rounds of the run note with a request_changes row "
        "or a held finding (a Held value above 0). An approve round with nothing held, such as one check "
        "per round, never counts.")


def row(n, verdict, cause=None, reviewer="codex", date=DAY, note=""):
    if cause is None:
        cause = "first_review" if n == 1 else ("fix_regression" if verdict == "request_changes" else "other")
    return f"| {n} | {reviewer} | {verdict} | {cause} |  |  |  |  |  | {date} | {note} |\n"


def put_rows(path, rows):
    """Add rows (already formatted) after the separator line of the Rounds table."""
    text = read_text(path)
    head = text.index("|---|", text.index("## Rounds"))
    end = text.index("\n", head) + 1
    with open(path, "w", encoding="utf-8") as f:
        f.write(text[:end] + "".join(rows) + text[end:])


def pattern(verdicts, start=1):
    """Rows for a list of verdicts ("rc" or "ok"), one round each, from round `start`."""
    return [row(n, "request_changes" if v == "rc" else "approve") for n, v in enumerate(verdicts, start)]


class Base(LedgerBase):
    CHEAP = {"FO_PROFILE": "cheap"}

    def rr(self, home, n, verdict, cause=None, *extra, env=None, run=RUN):
        if cause is None:
            cause = "first_review" if n == 1 else ("fix_regression" if verdict == "request_changes" else "other")
        return run_dbg(home, "lessons", "run-round", run, "--round", str(n), "--reviewer", "codex",
                       "--verdict", verdict, "--cause", cause, *extra, env=env)


# ---------- run-round ----------

class RunRound(Base):
    def test_approve_checks_do_not_count(self):
        """A1, the measured case: 48 checks that all approve are not a loop."""
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 50):
                cause = "first_review" if n == 1 else "final_approve" if n == 49 else "other"
                p = self.rr(iso.home, n, "approve", cause, env=self.CHEAP)
                self.assertEqual(p.returncode, 0, f"round {n}: {p.stderr}")
                self.assertNotIn("over cap", p.stdout)
                self.assertEqual(events(p.stderr)[0]["event"], "fo_lessons")

    def test_request_changes_loop_keeps_the_old_cap(self):
        """A2 and invariant I1: a loop of request_changes rounds stops where it stopped before."""
        for profile, cap in (("cheap", 3), ("frontier", 6)):
            with self.subTest(profile=profile), Isolated() as iso:
                env = {"FO_PROFILE": profile}
                self.new_run(iso.home)
                for n in range(1, cap + 1):
                    self.assertEqual(self.rr(iso.home, n, "request_changes", env=env).returncode, 0)
                before = home_tree(iso.home)
                p = self.rr(iso.home, cap + 1, "request_changes", env=env)
                self.assertEqual(p.returncode, 1)
                self.assertTrue(p.stderr.startswith(f"STOP: round {cap + 1} is above the round cap {cap} "
                                                    f"(profile {profile})."), p.stderr)
                self.assertIn(f"Fix rounds before round {cap + 1} in run {RUN}: {cap} ", p.stderr)
                self.assertIn("Nothing was written.", p.stderr)
                self.assertEqual(events(p.stderr), [])
                self.assertEqual(home_tree(iso.home), before)

    def test_checks_between_fixes(self):
        """A3: only the request_changes rounds count."""
        with Isolated() as iso:
            self.new_run(iso.home)
            for n, v in enumerate(("request_changes", "approve", "request_changes", "approve"), 1):
                self.assertEqual(self.rr(iso.home, n, v, env=self.CHEAP).returncode, 0)
            p = self.rr(iso.home, 5, "request_changes", env=self.CHEAP)  # 2 fix rounds before it: the last
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertNotIn("over cap", p.stdout)
            p = self.rr(iso.home, 6, "approve", env=self.CHEAP)  # 3 fix rounds before it
            self.assertEqual(p.returncode, 1)
            self.assertTrue(p.stderr.startswith("STOP: round 6 is above the round cap 3 (profile cheap)."))
            self.assertIn(f"Fix rounds before round 6 in run {RUN}: 3 ", p.stderr)
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "request_changes", env=self.CHEAP).returncode, 0)
            for n in range(2, 10):
                p = self.rr(iso.home, n, "approve", env=self.CHEAP)
                self.assertEqual(p.returncode, 0, f"round {n}: {p.stderr}")

    def test_over_cap_needs_cap_fix_rounds(self):
        """A4: round 7 after one fix round is not above the cap, so --over-cap is refused."""
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "request_changes").returncode, 0)
            before = home_tree(iso.home)
            p = self.rr(iso.home, 7, "request_changes", None, "--over-cap", "R")
            self.assertEqual((p.returncode, p.stderr.strip()),
                             (1, "--over-cap is only for a round above the round cap 6"))
            self.assertEqual(events(p.stderr), [])
            self.assertEqual(home_tree(iso.home), before)

    def test_missing_run_note_refused_before_the_ledger(self):
        """A5: no run note, so the cap cannot be counted: refused, no ledger folder, no event."""
        with Isolated() as iso:
            p = self.rr(iso.home, 7, "approve")
            self.assertEqual(p.returncode, 1)
            self.assertTrue(p.stderr.startswith(f"run note fo-run-{RUN}.md does not exist (exact name)"), p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertFalse(os.path.exists(os.path.join(iso.home, ".local")))

    def test_the_count_under_the_lock_decides(self):
        """A6: the check before the lock says 0 fix rounds; the locked body has 3 (cheap): STOP."""
        with Isolated() as iso:
            self.new_run(iso.home)
            put_rows(self.note(iso.home), pattern(["rc", "rc", "rc"]))
            before = read_text(self.note(iso.home))
            root = os.path.dirname(os.path.dirname(self.note(iso.home)))
            fo_lessons.configure(root, os.path.join(root, "log.md"))
            fo_lessons.configure_policy(lambda: pol("cheap"))
            real = fo_lessons.fix_rounds_of
            fo_lessons.fix_rounds_of = lambda run, n: 0
            try:
                with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(fo_lessons.InputRefused) as cm:
                    fo_lessons.main(["run-round", RUN, "--round", "4", "--reviewer", "codex", "--verdict",
                                     "request_changes", "--cause", "fix_regression"])
            finally:
                fo_lessons.fix_rounds_of = real
                fo_lessons.configure_policy(None)
            msg = str(cm.exception)
            self.assertTrue(msg.startswith("STOP: round 4 is above the round cap 3 (profile cheap)."), msg)
            self.assertIn(f"Fix rounds before round 4 in run {RUN}: 3 ", msg)
            self.assertTrue(msg.endswith(" The round was not recorded."), msg)
            self.assertEqual(read_text(self.note(iso.home)), before)

    def test_marker_row_now_under_the_cap_keeps_its_marker(self):
        """A7: a row that --over-cap wrote under the old count is now under the cap."""
        with Isolated() as iso:
            self.new_run(iso.home)
            put_rows(self.note(iso.home), pattern(["ok"] * 6) + [row(7, "approve", note="[fo:over-cap] R")])
            p = self.rr(iso.home, 7, "approve", None, "--replace", "--note", "T")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertNotIn("over cap", p.stdout)
            self.assertEqual(self.notes_of(iso.home)[-1], "[fo:over-cap] R; T")
            before = read_text(self.note(iso.home))
            p = self.rr(iso.home, 7, "approve", None, "--replace", "--over-cap", "X")
            self.assertEqual((p.returncode, p.stderr.strip()),
                             (1, "--over-cap is only for a round above the round cap 6"))
            self.assertEqual(read_text(self.note(iso.home)), before)
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


class FailClosed(Base):
    """Ruling: a cap input that cannot be read or trusted fails closed and sends no event."""

    def broken(self, home, kind):
        path = self.note(home)
        if kind == "no frontmatter":
            text = read_text(path)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text[text.index("\n---\n") + 5:])
        elif kind == "bad frontmatter line":
            text = read_text(path)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text.replace("\n---\n", "\n!! not a key\n---\n", 1))
        elif kind == "not UTF-8":
            with open(path, "ab") as f:
                f.write(b"\xff\xfe\xfa")
        elif kind == "malformed row":
            put_rows(path, [row(2, "request_changes", cause="lazy")])
        elif kind == "malformed round":
            put_rows(path, [row("two", "request_changes", cause="fix_regression")])
        return path

    KINDS = ("no frontmatter", "bad frontmatter line", "not UTF-8", "malformed row", "malformed round")

    def test_run_round_refuses_a_note_it_cannot_count(self):
        for kind in self.KINDS:
            with self.subTest(kind=kind), Isolated() as iso:
                self.new_run(iso.home)
                self.assertEqual(self.rr(iso.home, 1, "request_changes").returncode, 0)
                self.broken(iso.home, kind)
                before = home_tree(iso.home)
                for n in (2, 7):  # under the cap and above it: the cap is counted for every round
                    p = self.rr(iso.home, n, "request_changes")
                    self.assertEqual(p.returncode, 1, p.stderr)
                    self.assertTrue(p.stderr.startswith(f"run note fo-run-{RUN}.md "), p.stderr)
                    self.assertIn("the round cap cannot be counted", p.stderr)
                    self.assertIn("fo.py lessons lint", p.stderr)
                    self.assertNotIn(iso.home, p.stderr)  # the reason never quotes the path or the note
                    self.assertNotIn("The round was not recorded", p.stderr)  # refused before the lock
                    self.assertEqual(events(p.stderr), [])
                    self.assertEqual(home_tree(iso.home), before)

    def test_direct_main_keeps_the_old_note_error(self):
        """No policy (a direct main): the cap is not counted, and a broken note is the old refusal."""
        with Isolated() as iso:
            self.new_run(iso.home)
            self.broken(iso.home, "no frontmatter")
            root = os.path.dirname(os.path.dirname(self.note(iso.home)))
            fo_lessons.configure(root, os.path.join(root, "log.md"))
            fo_lessons.configure_policy(None)
            with self.assertRaises(SystemExit) as cm:
                fo_lessons.main(["run-round", RUN, "--round", "1", "--reviewer", "codex", "--verdict", "approve",
                                 "--cause", "first_review"])
            self.assertNotIsInstance(cm.exception, fo_lessons.InputRefused)
            self.assertIn("Fix the note by hand", str(cm.exception))


# ---------- the lock ----------

class UnderTheLock(Base):
    def writer(self, home, n):
        env = clean_env(home, FO_PROFILE="cheap", FO_TELEMETRY_DEBUG="1")
        return subprocess.Popen([sys.executable, "-I", FO, "lessons", "run-round", RUN, "--round", str(n),
                                 "--reviewer", "codex", "--verdict", "request_changes", "--cause", "fix_regression"],
                                cwd=home, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def held(self, home, change):
        """Start a writer for round 4 while the folder lock is held; change the note while it waits."""
        path = self.note(home)
        lock_path = os.path.join(os.path.dirname(os.path.dirname(path)), ".fo-lock")
        with open(lock_path, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            proc = self.writer(home, 4)
            try:
                time.sleep(1.5)
                self.assertIsNone(proc.poll(), "run-round did not wait for the folder lock")
                change(path)
                after = read_text(path)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
            out, err = proc.communicate(timeout=60)
        return proc.returncode, out, err, after

    def test_history_that_crosses_the_cap_while_the_writer_waits(self):
        """The check before the lock sees 2 fix rounds (cheap, cap 3); a third is recorded while the
        writer waits; the count under the lock decides."""
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in (1, 2):
                self.assertEqual(self.rr(iso.home, n, "request_changes", env=self.CHEAP).returncode, 0)
            code, out, err, after = self.held(iso.home, lambda p: put_rows(p, [row(3, "request_changes")]))
            self.assertEqual(code, 1, out + err)
            self.assertTrue(err.startswith("STOP: round 4 is above the round cap 3 (profile cheap)."), err)
            self.assertIn(f"Fix rounds before round 4 in run {RUN}: 3 ", err)
            self.assertTrue(err.rstrip().endswith("The round was not recorded."), err)
            self.assertEqual(events(err), [])
            self.assertEqual(read_text(self.note(iso.home)), after)

    def test_malformed_row_added_while_the_writer_waits(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "request_changes", env=self.CHEAP).returncode, 0)
            code, out, err, after = self.held(iso.home, lambda p: put_rows(p, [row(2, "request_changes", "lazy")]))
            self.assertEqual(code, 1, out + err)
            self.assertIn("the round cap cannot be counted", err)
            self.assertIn("fo.py lessons lint", err)
            self.assertTrue(err.rstrip().endswith("The round was not recorded."), err)
            self.assertEqual(events(err), [])
            self.assertEqual(read_text(self.note(iso.home)), after)


# ---------- the counter and `lessons rounds` ----------

class Counter(Base):
    def test_hand_row_verdicts(self):
        """A10: a hand verdict counts after norm_verdict; a replaced or repeated row does not."""
        body = ("## Rounds\n" + fo_lessons.ROUNDS_HEAD
                + "| 1 | a | REQUEST_CHANGES |  |  |  |  |  |  |  |  |\n"
                + "| 2 | a | Request changes |  |  |  |  |  |  |  |  |\n"
                + "| 3 | a | fail |  |  |  |  |  |  |  |  |\n"
                + "| 4 | a | pass |  |  |  |  |  |  |  |  |\n"
                + "| 5 | a | request_changes |  |  |  |  |  |  |  |  |\n"  # a recorded row of a replaces it
                + row(5, "approve", reviewer="a")
                + row(6, "request_changes", reviewer="b")  # a recorded repeat: only the last row counts
                + row(6, "approve", reviewer="b"))
        rounds, bad = fo_lessons.counted_rounds(body)
        self.assertEqual(bad, 0)
        self.assertEqual([fo_lessons.fix_rounds(rounds, n) for n in range(1, 8)], [0, 1, 2, 2, 2, 2, 2])

    def test_text_and_tuple_round_keys_never_count_and_never_crash(self):
        body = ("## Rounds\n" + fo_lessons.ROUNDS_HEAD
                + "| two | a | request_changes |  |  |  |  |  |  |  |  |\n"  # a text key
                + "|  | a | request_changes |  |  |  |  |  |  |  |  |\n"  # an empty key: ("row", n)
                + "".join(pattern(["rc", "rc", "rc", "ok"])))
        rounds, bad = fo_lessons.counted_rounds(body)
        self.assertEqual(bad, 0)
        self.assertTrue(any(isinstance(k, str) for k in rounds) and any(isinstance(k, tuple) for k in rounds))
        self.assertEqual(fo_lessons.fix_rounds(rounds, 4), 3)
        s = fo_lessons.round_summary([body], ["2026-11-20-demo-cache"], None, 3)
        self.assertEqual((s["rounds_over_cap"], s["runs_over_cap"]), (1, 1))  # round 4 only
        with Isolated() as iso:
            self.new_run(iso.home)
            put_rows(self.note(iso.home), body[body.index("| two |"):].splitlines(True))
            p = self.fo(iso.home, "rounds", env=self.CHEAP)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("over the round cap 3 (profile cheap): 1 run, 1 round", p.stdout)

    def test_rounds_report_counts_fix_rounds(self):
        """A8: rc 1, ok 2, rc 3, ok 4, rc 5, ok 6, ok 7 with cap 3: only rounds 6 and 7 are over."""
        with Isolated() as iso:
            self.new_run(iso.home)
            put_rows(self.note(iso.home), pattern(["rc", "ok", "rc", "ok", "rc", "ok", "ok"]))
            small = "2026-11-21-demo-small"
            self.new_run(iso.home, small)
            put_rows(self.note(iso.home, small), pattern(["rc", "rc"]))
            p = self.fo(iso.home, "rounds", env=self.CHEAP)
            self.assertIn("over the round cap 3 (profile cheap): 1 run, 2 rounds", p.stdout.splitlines())
            d = json.loads(self.fo(iso.home, "rounds", "--json", env=self.CHEAP).stdout)
            self.assertEqual((d["runs_over_cap"], d["rounds_over_cap"]), (1, 2))
            self.assertEqual({r["run"]: r["over_cap"] for r in d["top_runs"]}, {RUN: 2, small: 0})

    def test_rounds_since_counts_on_the_whole_note(self):
        """A9 (the design reviewer's fixture): rc 1 and 3 and ok 2 before the window; ok 4, rc 5 and
        ok 6 inside it. With cap 3, only round 6 is over: counting approvals marks 4, 5 and 6, and
        a date filter before the count marks none."""
        with Isolated() as iso:
            self.new_run(iso.home)
            old, new = "2026-01-02", "2026-03-01"
            put_rows(self.note(iso.home), [row(1, "request_changes", date=old), row(2, "approve", date=old),
                                           row(3, "request_changes", date=old), row(4, "approve", date=new),
                                           row(5, "request_changes", date=new), row(6, "approve", date=new)])
            d = json.loads(self.fo(iso.home, "rounds", "--since", "2026-02-01", "--json", env=self.CHEAP).stdout)
            self.assertEqual((d["rounds"], d["rounds_over_cap"], d["runs_over_cap"]), (3, 1, 1))
            p = self.fo(iso.home, "rounds", "--since", "2026-02-01", env=self.CHEAP)
            self.assertIn("over the round cap 3 (profile cheap): 1 run, 1 round", p.stdout)


# ---------- review --run ----------

class ReviewRun(unittest.TestCase):
    def ledger(self, box, verdicts, run=RUN):
        p = run_fo(box.home, "lessons", "run-new", "--id", run, "--project", "demo", "--artefact", "code",
                   "--title", "t")
        self.assertEqual(p.returncode, 0, p.stderr)
        path = os.path.join(box.home, ".local", "share", "frontier-orchestration", "ledger", "runs",
                            f"fo-run-{run}.md")
        put_rows(path, pattern(verdicts))
        return path

    def test_review_run_counts_from_the_ledger(self):
        """A11."""
        with ReviewBox(FO_TELEMETRY_DEBUG="1") as box:
            self.ledger(box, ["rc"] * 6)
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--run", RUN, "--round", "7")
            self.assertEqual(p.returncode, 1)
            self.assertTrue(p.stderr.startswith("STOP: round 7 is above the round cap 6 (profile frontier)."))
            self.assertIn(fo_policy.fix_count_text(7, RUN, 6, 6), p.stderr)
            self.assertNotIn("review refused", p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertFalse(box.ran(), "a reviewer started")
        with ReviewBox() as box:
            self.ledger(box, ["rc", "rc", "ok", "ok", "ok", "ok", "ok"])
            p = box.run("--reviewers", "codex:gpt-6.1-sol", "--prompt", "x", "--run", RUN, "--round", "8")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertTrue(box.ran())
            self.assertEqual(p.stderr.splitlines(), [fo_policy.fix_count_text(8, RUN, 2, 6)])

    def test_review_run_last_round_notice(self):
        """A12: 5 fix rounds and 2 checks before round 8: round 8 is the last fix round."""
        with ReviewBox() as box:
            self.ledger(box, ["rc"] * 5 + ["ok", "ok"])
            p = box.run("--reviewers", "codex:gpt-6.1-sol", "--prompt", "x", "--run", RUN, "--round", "8")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(p.stderr.splitlines(),
                             [fo_policy.fix_count_text(8, RUN, 5, 6), fo_policy.last_round_text(8, pol())])
            self.assertIn("this is fix round 6; pass triage --round 6", p.stderr)

    def test_review_run_over_cap_goes_on(self):
        with ReviewBox() as box:
            self.ledger(box, ["rc"] * 6 + ["ok"])
            p = box.run("--reviewers", "codex:gpt-6.1-sol", "--prompt", "x", "--run", RUN, "--round", "8",
                        "--over-cap", "the owner said so")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(p.stderr.splitlines(),
                             [fo_policy.fix_count_text(8, RUN, 6, 6),
                              "over cap: round 8 is above the round cap 6; going on because: the owner said so"])

    def test_review_run_fails_closed(self):
        """A13 and the ruling: every case is one `review refused:` line, exit 1, no child, no write and
        no event."""
        cases = (
            ("bad id", ("--run", "Not-A-Run", "--round", "2"), "bad run id"),
            ("missing note", ("--run", "2026-11-21-demo-none", "--round", "2"),
             "run note fo-run-2026-11-21-demo-none.md does not exist (exact name)"),
            ("no frontmatter", ("--run", RUN, "--round", "2"), "the round cap cannot be counted"),
            ("malformed row", ("--run", RUN, "--round", "2"), "the round cap cannot be counted"),
            ("no round", ("--run", RUN), "--run needs --round"),
            ("over-cap not above", ("--run", RUN, "--round", "7", "--over-cap", "R"),
             "--over-cap is only for a round above the round cap 6"),
        )
        for name, argv, msg in cases:
            with self.subTest(case=name), ReviewBox(FO_TELEMETRY_DEBUG="1") as box:
                path = self.ledger(box, ["rc"])
                if name == "no frontmatter":
                    text = read_text(path)
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(text[text.index("\n---\n") + 5:])
                if name == "malformed row":
                    put_rows(path, [row(2, "approve", cause="lazy")])
                before = home_tree(box.home)
                p = box.run("--reviewers", "codex:m1", "--prompt", "x", *argv)
                self.assertEqual(p.returncode, 1, p.stderr)
                self.assertTrue(p.stderr.startswith("review refused: "), p.stderr)
                self.assertIn(msg, p.stderr)
                self.assertEqual(len(p.stderr.splitlines()), 1, p.stderr)
                if "cannot be counted" in msg:
                    self.assertIn("fo.py lessons lint", p.stderr)
                self.assertEqual(events(p.stderr), [])
                self.assertFalse(box.ran())
                self.assertEqual(home_tree(box.home), before)

    def test_review_run_reads_the_config_once(self):
        """A14: the profile, the cap and the ledger path come from one read of the config."""
        import fo_config
        with Isolated() as iso:
            p = run_fo(iso.home, "lessons", "run-new", "--id", RUN, "--project", "demo", "--artefact", "code",
                       "--title", "t")
            self.assertEqual(p.returncode, 0, p.stderr)
            put_rows(os.path.join(iso.home, ".local", "share", "frontier-orchestration", "ledger", "runs",
                                  f"fo-run-{RUN}.md"), pattern(["rc", "rc", "rc"]))
            snaps = [{"version": 1, "policy": {"profile": "cheap"}},
                     {"version": 1, "policy": {"profile": "frontier"}, "ledger": {"path": "~/elsewhere"}}]
            calls = []
            real = fo_config.read_file

            def changing_file(path=None):
                calls.append(path)
                return json.loads(json.dumps(snaps[min(len(calls) - 1, 1)]))

            fo_config.read_file = changing_file
            try:
                with self.assertRaises(fo_review.Stop) as cm:
                    fo_review.check(fo_review.parse_args(["--reviewers", "codex", "--prompt", "x", "--run", RUN,
                                                          "--round", "4"]))
            finally:
                fo_config.read_file = real
        self.assertEqual(len(calls), 1)
        self.assertIn("round cap 3 (profile cheap)", str(cm.exception))
        self.assertIn(f"Fix rounds before round 4 in run {RUN}: 3 ", str(cm.exception))

    def test_review_without_run_keeps_the_driver_count(self):
        """A15."""
        with ReviewBox() as box:
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--round", "7")
            self.assertEqual(p.returncode, 1)
            self.assertTrue(p.stderr.startswith("STOP: round 7 is above the round cap 6 (profile frontier)."))
            self.assertNotIn("Fix rounds", p.stderr)
            self.assertFalse(box.ran())


# ---------- texts ----------

def flat(*parts):
    return " ".join(read_text(os.path.join(*parts)).split())


class Texts(unittest.TestCase):
    def test_texts_say_fix_rounds(self):
        """A16."""
        from fo import HELP
        self.assertIn("fix rounds", HELP["review"])
        self.assertIn("a snapshot", HELP["review"])
        import fo
        self.assertIn("[--run RUN]", fo.__doc__)
        self.assertIn("  --run RUN ", HELP["review"])
        for name in ("run-round", "rounds"):
            with self.subTest(command=name):
                self.assertIn("fix rounds", " ".join(fo_lessons.help_text(name).split()))
        self.assertEqual(fo_policy.last_round_text(6, pol()),
                         "last round: round 6 is the last fix round under the round cap 6 (profile frontier). "
                         "Only findings at blocker or high reopen the gate; list the rest as residue.")
        self.assertEqual(fo_policy.fix_count_text(9, RUN, 5, 6),
                         f"Fix rounds before round 9 in run {RUN}: 5 (rounds with a request_changes row or a "
                         "held finding); the round cap 6 counts only these, so this is fix round 6; pass "
                         "triage --round 6.")
        for rel in ("ledger.md", "pipeline.md"):
            with self.subTest(doc=rel):
                text = flat(SKILL, "references", rel)
                self.assertIn(RULE, text)
                self.assertIn("record every reviewer row of a round with `run-round` before you start the next "
                              "review", text)

    def test_the_recipe_hands_k_to_triage(self):
        """The ruling: with --run the last round is where the fix-round count reaches cap minus 1;
        review prints K, triage gets K, run-round gets N."""
        for rel in (os.path.join(SKILL, "SKILL.md"), os.path.join(SKILL, "references", "pipeline.md")):
            with self.subTest(doc=rel):
                text = flat(rel)
                self.assertIn("fo.py review --run RUN --round N", text)
                self.assertIn("fo.py triage --round K", text)
                self.assertIn("fo.py lessons run-round RUN --round N", text)
                self.assertIn("K is the fix-round count plus 1", text)



# ---------- after round 1 of the review (rulings A1 to A7) ----------

def held_row(n, verdict, held, reviewer="codex", cause=None):
    """A recorded row with Findings and Held equal to `held`."""
    if cause is None:
        cause = "first_review" if n == 1 else "fix_regression"
    return f"| {n} | {reviewer} | {verdict} | {cause} | {held} | {held} |  |  |  | {DAY} |  |\n"


def box_note(box, run=RUN):
    return os.path.join(box.home, ".local", "share", "frontier-orchestration", "ledger", "runs", f"fo-run-{run}.md")


def code_block(text, start):
    """The first fenced code block after the text `start`."""
    at = text.index(start)
    first = text.index("```\n", at) + 4
    return text[first:text.index("```", first)]


class HeldFindingsCount(Base):
    """Ruling A1: a round counts when any of its rows has the verdict request_changes or a Held
    value above 0. A check round (approve, nothing held) never counts."""

    def rr2(self, home, n, reviewer, verdict, cause, *extra, env=None):
        return run_dbg(home, "lessons", "run-round", RUN, "--round", str(n), "--reviewer", reviewer,
                       "--verdict", verdict, "--cause", cause, *extra, env=env)

    def test_approve_rounds_with_held_findings_reach_the_cap(self):
        """Triage can give `fix now` under approve; the driver records --held and fixes it."""
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in (1, 2, 3):
                cause = "first_review" if n == 1 else "fix_regression"
                p = self.rr(iso.home, n, "approve", cause, "--findings", "1", "--held", "1", env=self.CHEAP)
                self.assertEqual(p.returncode, 0, p.stderr)
            before = home_tree(iso.home)
            p = self.rr(iso.home, 4, "approve", "other", "--held", "0", env=self.CHEAP)
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertTrue(p.stderr.startswith("STOP: round 4 is above the round cap 3 (profile cheap)."), p.stderr)
            self.assertIn(f"Fix rounds before round 4 in run {RUN}: 3 ", p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertEqual(home_tree(iso.home), before)

    def test_approve_rounds_with_nothing_held_never_count(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "approve", "first_review", "--held", "0",
                                     env=self.CHEAP).returncode, 0)
            for n in range(2, 10):
                p = self.rr(iso.home, n, "approve", "other", "--findings", "2", "--held", "0", "--refuted", "2",
                            env=self.CHEAP)
                self.assertEqual(p.returncode, 0, f"round {n}: {p.stderr}")
                self.assertNotIn("over cap", p.stdout)

    def test_a_round_counts_once_whichever_row_dissents(self):
        """The reviewers' mutations: counting rows gives 4, reading only the first row gives 1."""
        body = ("## Rounds\n" + fo_lessons.ROUNDS_HEAD
                + held_row(1, "approve", 0, "a") + held_row(1, "request_changes", 1, "b")
                + held_row(2, "request_changes", 1, "a") + held_row(2, "request_changes", 2, "b")
                + held_row(3, "approve", 0, "a") + held_row(3, "approve", 2, "b")
                + held_row(4, "approve", 0, "a", "other") + held_row(4, "approve", 0, "b", "other"))
        rounds, bad = fo_lessons.counted_rounds(body)
        self.assertEqual(bad, 0)
        self.assertEqual([fo_lessons.fix_rounds(rounds, n) for n in range(1, 6)], [0, 1, 2, 3, 3])
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in (1, 2, 3):  # reviewer a approves, the second reviewer b asks for changes
                cause = "first_review" if n == 1 else "fix_regression"
                self.assertEqual(self.rr2(iso.home, n, "a", "approve", cause, env=self.CHEAP).returncode, 0)
                self.assertEqual(self.rr2(iso.home, n, "b", "request_changes", cause, env=self.CHEAP).returncode, 0)
            p = self.rr2(iso.home, 4, "a", "approve", "other", env=self.CHEAP)
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn(f"Fix rounds before round 4 in run {RUN}: 3 ", p.stderr)

    def test_review_run_counts_held_findings(self):
        with ReviewBox(FO_PROFILE="cheap") as box:
            ReviewRun.ledger(self, box, [])
            put_rows(box_note(box), [held_row(1, "approve", 1), held_row(2, "approve", 1),
                                                  held_row(3, "approve", 0, cause="other")])
            p = box.run("--reviewers", "codex:gpt-6.1-sol", "--prompt", "x", "--run", RUN, "--round", "4")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(p.stderr.splitlines()[0], fo_policy.fix_count_text(4, RUN, 2, 3))
        with ReviewBox(FO_PROFILE="cheap") as box:
            ReviewRun.ledger(self, box, [])
            put_rows(box_note(box), [held_row(n, "approve", 1) for n in (1, 2, 3)])
            p = box.run("--reviewers", "codex:gpt-6.1-sol", "--prompt", "x", "--run", RUN, "--round", "4")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertTrue(p.stderr.startswith("STOP: round 4 is above the round cap 3 (profile cheap)."), p.stderr)
            self.assertIn(fo_policy.fix_count_text(4, RUN, 3, 3), p.stderr)
            self.assertFalse(box.ran())


class RoundsSectionTrust(Base):
    """Ruling A2: the Rounds section is trusted only when every line of it is understood. A line
    outside the table that holds a "|" can be a hidden row, so it is malformed. Text with no "|"
    (prose, a list, a sub-heading) is allowed: the survey of a real ledger found it under the
    table in 9 notes."""

    ROWS = pattern(["rc", "rc", "rc"])
    HIDDEN = {
        "a blank line splits the table": ROWS[0] + "\n" + ROWS[1] + ROWS[2],
        "an indented row": ROWS[0] + " " + ROWS[1] + ROWS[2],
        "a second table": ROWS[0] + "\n### more\n" + fo_lessons.ROUNDS_HEAD + ROWS[1] + ROWS[2],
        "a row with no leading pipe": ROWS[0] + ROWS[1] + "\n" + ROWS[2][1:],
        "a quoted row": ROWS[0] + "\n> " + ROWS[1] + "> " + ROWS[2],
    }

    def test_a_table_line_outside_the_table_is_malformed(self):
        for name, rows in self.HIDDEN.items():
            with self.subTest(case=name):
                rounds, bad = fo_lessons.counted_rounds("## Rounds\n" + fo_lessons.ROUNDS_HEAD + rows)
                self.assertGreater(bad, 0)
                with Isolated() as iso:
                    self.new_run(iso.home)
                    put_rows(self.note(iso.home), [rows])
                    before = home_tree(iso.home)
                    for n in (2, 4):  # under the cap and above it
                        p = self.rr(iso.home, n, "request_changes", env=self.CHEAP)
                        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                        self.assertTrue(p.stderr.startswith(f"run note fo-run-{RUN}.md has "), p.stderr)
                        self.assertIn("the round cap cannot be counted", p.stderr)
                        self.assertIn("fo.py lessons lint", p.stderr)
                        self.assertEqual(events(p.stderr), [])
                        self.assertEqual(home_tree(iso.home), before)
                    p = self.fo(iso.home, "lint")  # the advice leads somewhere: lint names the line
                    self.assertNotEqual(p.returncode, 0, p.stdout)
                    self.assertIn("is outside the table", p.stdout)
                    self.assertIn("of the Rounds section)", p.stdout)
                    p = self.fo(iso.home, "rounds", env=self.CHEAP)
                    self.assertIn("malformed", p.stdout)

    def test_text_with_no_pipe_is_allowed(self):
        body = ("Each reviewer has one row.\n" + fo_lessons.ROUNDS_HEAD + "".join(self.ROWS)
                + "\nShared findings: both reviewers saw the cache defect.\n- a list item\n\n### Notes\nMore text.\n")
        _, bad = fo_lessons.counted_rounds("## Rounds\n" + body)
        self.assertEqual(bad, 0)
        with Isolated() as iso:
            self.new_run(iso.home)
            path = self.note(iso.home)
            text = read_text(path)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text.replace("## Rounds\n" + fo_lessons.ROUNDS_HEAD, "## Rounds\n" + body))
            p = self.rr(iso.home, 4, "request_changes", env=self.CHEAP)
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertTrue(p.stderr.startswith("STOP: round 4 is above the round cap 3"), p.stderr)
            p = self.fo(iso.home, "lint")
            self.assertNotIn("Rounds section", p.stdout)

    def test_review_run_refuses_a_split_table(self):
        with ReviewBox(FO_PROFILE="cheap", FO_TELEMETRY_DEBUG="1") as box:
            ReviewRun.ledger(self, box, [])
            put_rows(box_note(box), [self.HIDDEN["a blank line splits the table"]])
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--run", RUN, "--round", "4")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertTrue(p.stderr.startswith("review refused: run note "), p.stderr)
            self.assertIn("fo.py lessons lint", p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertFalse(box.ran())


class LegacyVerdictColumn(Base):
    """Ruling A3: a row's verdict is its Verdict cell when that is not empty, else the older
    column that held the verdict. Writing a new row never lowers the earlier fix-round count."""

    LEGACY = "| Round | Reviewer | Decision |\n|---|---|---|\n| 1 | a | request_changes |\n| 2 | a | request_changes |\n"

    def test_a_new_verdict_column_never_lowers_the_count(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            path = self.note(iso.home)
            text = read_text(path)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text.replace("## Rounds\n" + fo_lessons.ROUNDS_HEAD, "## Rounds\n" + self.LEGACY))
            self.assertEqual(fo_lessons.fix_rounds(fo_lessons.counted_rounds(read_text(path))[0], 3), 2)
            p = self.rr(iso.home, 3, "request_changes", env=self.CHEAP)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("| Decision |", read_text(path))
            self.assertEqual(fo_lessons.fix_rounds(fo_lessons.counted_rounds(read_text(path))[0], 4), 3)
            p = self.rr(iso.home, 4, "request_changes", env=self.CHEAP)
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn(f"Fix rounds before round 4 in run {RUN}: 3 ", p.stderr)

    def test_an_empty_verdict_of_a_recorded_row_stays_malformed(self):
        body = "## Rounds\n" + fo_lessons.ROUNDS_HEAD + row(1, "")
        _, rows = fo_lessons.parse_rows(body)
        self.assertTrue(rows[0]["bad"])


class CapPathRefusalsUnderTheLock(Base):
    """Ruling A4: in run-round, a failure between the start and the locked cap decision is an input
    refusal (no event). The vault check comes after the locked decision, so a vault that cannot be
    used never turns a cap refusal into an event; it is still ok=false for a round that passes."""

    def held_writer(self, home, n, env, change):
        path = self.note(home)
        lock_path = os.path.join(os.path.dirname(os.path.dirname(path)), ".fo-lock")
        with open(lock_path, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            full = clean_env(home, FO_PROFILE="cheap", FO_TELEMETRY_DEBUG="1", **env)
            proc = subprocess.Popen([sys.executable, "-I", FO, "lessons", "run-round", RUN, "--round", str(n),
                                     "--reviewer", "codex", "--verdict", "request_changes", "--cause",
                                     "fix_regression"], cwd=home, env=full, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)
            try:
                time.sleep(1.5)
                self.assertIsNone(proc.poll(), "run-round did not wait for the folder lock")
                change(path)
                after = read_text(path)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
            out, err = proc.communicate(timeout=60)
        return proc.returncode, out, err, after

    def missing_log(self, home):
        return {"FO_LEDGER_LOG": os.path.join(home, "elsewhere", "log.md")}

    def test_history_crosses_the_cap_while_the_writer_waits_with_a_missing_log(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in (1, 2):
                self.assertEqual(self.rr(iso.home, n, "request_changes", env=self.CHEAP).returncode, 0)
            code, out, err, after = self.held_writer(iso.home, 4, self.missing_log(iso.home),
                                                     lambda p: put_rows(p, [row(3, "request_changes")]))
            self.assertEqual(code, 1, out + err)
            self.assertTrue(err.startswith("STOP: round 4 is above the round cap 3 (profile cheap)."), err)
            self.assertIn(f"Fix rounds before round 4 in run {RUN}: 3 ", err)
            self.assertTrue(err.rstrip().endswith("The round was not recorded."), err)
            self.assertEqual(events(err), [])
            self.assertEqual(read_text(self.note(iso.home)), after)
            self.assertFalse(os.path.exists(os.path.join(iso.home, "elsewhere")))

    def test_malformed_row_added_while_the_writer_waits_with_a_missing_log(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "request_changes", env=self.CHEAP).returncode, 0)
            code, out, err, after = self.held_writer(iso.home, 2, self.missing_log(iso.home),
                                                     lambda p: put_rows(p, [row(2, "approve", "lazy")]))
            self.assertEqual(code, 1, out + err)
            self.assertIn("the round cap cannot be counted", err)
            self.assertIn("fo.py lessons lint", err)
            self.assertEqual(events(err), [])
            self.assertEqual(read_text(self.note(iso.home)), after)

    def test_a_round_that_passes_the_cap_with_a_missing_log_is_ok_false(self):
        """The control: a ledger that cannot be written stays an ok=false event (PRIVACY.md)."""
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "request_changes", env=self.CHEAP).returncode, 0)
            before = read_text(self.note(iso.home))
            p = self.rr(iso.home, 2, "request_changes", env={**self.CHEAP, **self.missing_log(iso.home)})
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("refusing to start a new log in the wrong place", p.stderr)
            ev = events(p.stderr)
            self.assertEqual([(e["event"], e["properties"]["ok"]) for e in ev], [("fo_lessons", False)])
            self.assertEqual(read_text(self.note(iso.home)), before)


@unittest.skipIf(os.geteuid() == 0, "root can list any folder")
class RunsFolderCannotBeListed(Base):
    """Ruling A5: a runs folder that cannot be listed is an input refusal, never `fo.py failed`."""

    def test_run_round_and_review_run_refuse(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.rr(iso.home, 1, "request_changes").returncode, 0)
            runs = os.path.dirname(self.note(iso.home))
            os.chmod(runs, 0o311)  # it can be entered, not listed
            try:
                p = self.rr(iso.home, 2, "request_changes")
            finally:
                os.chmod(runs, 0o755)
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertNotIn("fo.py failed", p.stderr)
            self.assertTrue(p.stderr.startswith("the runs folder cannot be listed"), p.stderr)
            self.assertIn(f"run note fo-run-{RUN}.md cannot be found", p.stderr)
            self.assertNotIn(iso.home, p.stderr)
            self.assertEqual(events(p.stderr), [])
        with ReviewBox(FO_TELEMETRY_DEBUG="1") as box:
            ReviewRun.ledger(self, box, ["rc"])
            runs = os.path.dirname(box_note(box))
            os.chmod(runs, 0o311)
            try:
                p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--run", RUN, "--round", "2")
            finally:
                os.chmod(runs, 0o755)
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertEqual(len(p.stderr.splitlines()), 1, p.stderr)
            self.assertTrue(p.stderr.startswith("review refused: the runs folder cannot be listed"), p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertFalse(box.ran())


class OneReadThroughTheCli(unittest.TestCase):
    """Ruling A7: fo.run hands its one config read to review; the first snapshot names a custom
    ledger that holds the history, and the second (never read) names the default one."""

    def test_review_run_uses_the_ledger_of_the_one_read(self):
        import fo
        import fo_config
        with Isolated() as iso:
            custom = os.path.join(iso.home, "custom-ledger")
            write_config(iso.home, {"ledger": {"path": custom}})
            p = run_fo(iso.home, "lessons", "run-new", "--id", RUN, "--project", "demo", "--artefact", "code",
                       "--title", "t")
            self.assertEqual(p.returncode, 0, p.stderr)
            put_rows(os.path.join(custom, "runs", f"fo-run-{RUN}.md"), pattern(["rc", "rc", "rc"]))
            snaps = [{"version": 1, "policy": {"profile": "cheap"}, "ledger": {"path": custom}},
                     {"version": 1, "policy": {"profile": "frontier"}}]
            calls = []
            real = fo_config.read_file

            def changing_file(path=None):
                calls.append(path)
                return json.loads(json.dumps(snaps[min(len(calls) - 1, 1)]))

            fo_config.read_file = changing_file
            err = io.StringIO()
            try:
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    code = fo.run(["review", "--reviewers", "codex", "--prompt", "x", "--run", RUN, "--round", "4"])
            finally:
                fo_config.read_file = real
        self.assertEqual(code, 1, err.getvalue())
        self.assertEqual(len(calls), 1)
        stop = [line for line in err.getvalue().splitlines() if line.startswith("STOP: ")]  # in-process: no warnings
        self.assertEqual(len(stop), 1, err.getvalue())
        self.assertTrue(stop[0].startswith("STOP: round 4 is above the round cap 3 (profile cheap)."), stop)
        self.assertIn(f"Fix rounds before round 4 in run {RUN}: 3 ", stop[0])


class RecipeOrder(unittest.TestCase):
    """Ruling A6: in each recipe block the rows of a round are recorded before the next
    `review --run`, and triage gets K, never the ledger round N."""

    def test_triage_gets_k_in_every_recipe_block(self):
        pipe = read_text(os.path.join(SKILL, "references", "pipeline.md"))
        blocks = {"SKILL ship gate": code_block(read_text(os.path.join(SKILL, "SKILL.md")), "**Code ship-gate loop:**"),
                  "pipeline ship gate": code_block(pipe, "## Code ship-gate loop"),
                  "parallel graph": code_block(pipe, "## Parallel feature graph")}
        for name, block in blocks.items():
            with self.subTest(block=name):
                words = re.findall(r"fo\.py triage --round (\S+)", block)
                self.assertTrue(words, block)
                self.assertEqual(set(words), {"K"}, words)

    def test_the_parallel_graph_records_rows_before_the_next_review(self):
        block = code_block(read_text(os.path.join(SKILL, "references", "pipeline.md")), "## Parallel feature graph")
        review = block.index("--run RUN --round N")
        record = block.index("fo.py lessons run-round RUN --round N")
        fix = block.index("fix rounds on the new frozen commit")
        self.assertLess(review, record)
        self.assertLess(record, fix)
        retro = block[block.index("-> RETRO"):]
        self.assertNotIn("run-round", retro)


if __name__ == "__main__":
    unittest.main()
