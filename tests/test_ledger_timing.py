"""Stage timing in a run note: `lessons run-time`, the run-close summary and lint of timing rows."""

from __future__ import annotations

import fcntl
import os
import re
import subprocess
import sys
import threading
import time
import unittest

from helpers import FO, Isolated, clean_env, read_text, run_fo

RUN = "2026-11-20-demo-cache"
STAGES = ["write", "check", "review", "verify", "fix", "integrate", "wait", "other"]

# A run note as run-new wrote it before the Timing table existed.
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
| Round | Reviewer | Verdict | Findings | Held | Refuted | Introduced / pre-existing | Fix design given |
|---|---|---|---|---|---|---|---|
| 1 | m | pass | 0 | 0 | 0 | - | - |

## What converged it

## Lessons
"""


def ledger(home: str) -> str:
    return os.path.join(home, ".local", "share", "frontier-orchestration", "ledger")


def note_path(home: str, run: str = RUN) -> str:
    return os.path.join(ledger(home), "runs", f"fo-run-{run}.md")


def timing_section(text: str) -> str:
    m = re.search(r"(?ms)^## Timing\n(.*?)(?=^## |\Z)", text)
    return m.group(1) if m else ""


def data_rows(text: str) -> list:
    return [line for line in timing_section(text).splitlines()
            if line.startswith("|") and not line.startswith("| Stage |") and not line.startswith("|---")]


class LedgerTimingTests(unittest.TestCase):
    def fo(self, home, *args):
        return run_fo(home, "lessons", *args)

    def new_run(self, home, run=RUN):
        p = self.fo(home, "run-new", "--id", run, "--project", "demo", "--artefact", "code", "--title", "t")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_template_has_timing_after_rounds(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            text = read_text(note_path(iso.home))
            self.assertIn("## Timing\n| Stage | Seconds | Note |\n|---|---|---|\n", text)
            heads = re.findall(r"(?m)^## (.+)$", text)
            self.assertEqual(heads[heads.index("Rounds") + 1], "Timing")
            self.assertEqual(self.fo(iso.home, "lint").returncode, 0)

    def test_happy_path_row_and_log(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            p = self.fo(iso.home, "run-time", RUN, "--stage", "review", "--seconds", "12.5", "--note", "round 1")
            self.assertEqual(p.returncode, 0, p.stderr)
            text = read_text(note_path(iso.home))
            self.assertEqual(data_rows(text), ["| review | 12.5 | round 1 |"])
            self.assertIn("## What converged it", text.split("| review | 12.5 | round 1 |")[1])
            log = read_text(os.path.join(ledger(iso.home), "log.md"))
            self.assertIn(f"run {RUN} timing", log)
            p = self.fo(iso.home, "run-time", RUN, "--stage", "write", "--seconds", "7.04")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(data_rows(read_text(note_path(iso.home)))[1], "| write | 7 |  |")
            self.assertEqual(self.fo(iso.home, "lint").returncode, 0)

    def test_old_note_without_section_gets_one_after_rounds(self):
        with Isolated() as iso:
            self.fo(iso.home, "init")
            with open(note_path(iso.home), "w", encoding="utf-8") as f:
                f.write(OLD_NOTE.format(run=RUN))
            self.assertEqual(self.fo(iso.home, "lint").returncode, 0, "no Timing section must be fine")
            p = self.fo(iso.home, "run-time", RUN, "--stage", "fix", "--seconds", "30")
            self.assertEqual(p.returncode, 0, p.stderr)
            text = read_text(note_path(iso.home))
            heads = re.findall(r"(?m)^## (.+)$", text)
            self.assertEqual(heads, ["Routing", "Rounds", "Timing", "What converged it", "Lessons"])
            self.assertIn("| 1 | m | pass | 0 | 0 | 0 | - | - |\n\n## Timing\n", text)
            self.assertEqual(data_rows(text), ["| fix | 30 |  |"])

    def test_old_note_without_rounds_gets_section_at_end(self):
        with Isolated() as iso:
            self.fo(iso.home, "init")
            note = OLD_NOTE.format(run=RUN).split("## Rounds")[0]  # Routing is the last section
            with open(note_path(iso.home), "w", encoding="utf-8") as f:
                f.write(note)
            p = self.fo(iso.home, "run-time", RUN, "--stage", "wait", "--seconds", "5")
            self.assertEqual(p.returncode, 0, p.stderr)
            text = read_text(note_path(iso.home))
            self.assertTrue(text.endswith("## Timing\n| Stage | Seconds | Note |\n|---|---|---|\n| wait | 5 |  |\n"),
                            text[-200:])

    def test_refusals(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            before = read_text(note_path(iso.home))
            p = self.fo(iso.home, "run-time", RUN, "--stage", "nap", "--seconds", "1")
            self.assertNotEqual(p.returncode, 0)
            for s in STAGES:
                self.assertIn(s, p.stderr)
            for bad in ("-1", "nan", "inf", "-inf", "1e3", "ten", "", "1,5", "0x10", "1.", ".5", "+3", "1e999"):
                p = self.fo(iso.home, "run-time", RUN, "--stage", "write", f"--seconds={bad}")
                self.assertNotEqual(p.returncode, 0, bad)
                self.assertIn("--seconds must be a number >= 0", p.stderr, bad)
            p = self.fo(iso.home, "run-time", "2026-01-01-no-such-run", "--stage", "write", "--seconds", "1")
            q = self.fo(iso.home, "run-close", "2026-01-01-no-such-run")
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("does not exist", p.stderr)
            self.assertEqual(p.stderr, q.stderr, "unknown run: same error as run-close")
            p = self.fo(iso.home, "run-time", "Bad Run", "--stage", "write", "--seconds", "1")
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("bad run id", p.stderr)
            self.assertEqual(read_text(note_path(iso.home)), before, "a refused call changed the note")

    def test_closed_run_accepts_rows(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.assertEqual(self.fo(iso.home, "run-close", RUN).returncode, 0)
            p = self.fo(iso.home, "run-time", RUN, "--stage", "integrate", "--seconds", "60")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(data_rows(read_text(note_path(iso.home))), ["| integrate | 60 |  |"])

    def test_pipe_and_newline_in_note_cannot_break_the_table(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            p = self.fo(iso.home, "run-time", RUN, "--stage", "check", "--seconds", "3",
                        "--note", "a | b\n## Evil\n| c |")
            self.assertEqual(p.returncode, 0, p.stderr)
            text = read_text(note_path(iso.home))
            self.assertNotIn("\n## Evil", text)
            rows = data_rows(text)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].count("|"), 4, rows[0])
            self.assertEqual(self.fo(iso.home, "lint").returncode, 0)

    def test_close_prints_summary_and_slowest_stage(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for stage, secs in (("write", "540"), ("review", "1000"), ("verify", "300"), ("review", "260.5")):
                self.assertEqual(self.fo(iso.home, "run-time", RUN, "--stage", stage, "--seconds", secs).returncode, 0)
            p = self.fo(iso.home, "run-close", RUN)
            self.assertEqual(p.returncode, 0, p.stderr)
            lines = p.stdout.splitlines()
            self.assertEqual(lines[0], f"{RUN} closed")
            self.assertEqual(lines[1], "timing: 2100.5 s recorded")
            self.assertEqual([ln.split()[0] for ln in lines[2:5]], ["review", "write", "verify"])
            self.assertEqual([ln.split()[1] for ln in lines[2:5]], ["1260.5", "540", "300"])
            self.assertEqual(lines[5], "slowest stage: review (1260.5 s, 60% of the recorded time)")
            self.assertEqual(len(lines), 6)

    def test_close_without_rows_prints_nothing_extra(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            p = self.fo(iso.home, "run-close", RUN)
            self.assertEqual(p.stdout, f"{RUN} closed\n")

    def test_lint_reports_bad_rows(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.fo(iso.home, "run-time", RUN, "--stage", "write", "--seconds", "1")
            path = note_path(iso.home)
            text = read_text(path).replace("| write | 1 |  |\n",
                                           "| write | 1 |  |\n| nap | 5 | x |\n| fix | ten | y |\n| fix | -2 | z |\n")
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 1)
            self.assertIn("0 lessons, 3 problem(s)", p.stdout)
            self.assertEqual(p.stdout.count("stage is not one of"), 1)
            self.assertEqual(p.stdout.count("seconds is not a number"), 2)
            self.assertNotIn("nap", p.stdout, "lint echoed the row text")
            close = self.fo(iso.home, "run-close", RUN)
            self.assertIn("(3 malformed timing row(s) not counted; run lint)", close.stdout)
            self.assertIn("slowest stage: write (1 s, 100% of the recorded time)", close.stdout)

    def test_parallel_writers_lose_no_row(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            errors = []
            start = threading.Barrier(3)

            def writer(tag):
                start.wait()
                for i in range(6):
                    p = self.fo(iso.home, "run-time", RUN, "--stage", "other", "--seconds", "1",
                                "--note", f"{tag}-{i}")
                    if p.returncode != 0:
                        errors.append(p.stderr)

            threads = [threading.Thread(target=writer, args=(t,)) for t in ("a", "b", "c")]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            notes = sorted(r.split("|")[3].strip() for r in data_rows(read_text(note_path(iso.home))))
            self.assertEqual(notes, sorted(f"{t}-{i}" for t in "abc" for i in range(6)))
            self.assertIn("timing: 18 s recorded", self.fo(iso.home, "run-close", RUN).stdout)

    def test_writer_waits_for_the_folder_lock(self):
        """Deterministic half of the check above: a writer that holds the real folder lock
        blocks run-time until it lets go, so no read-modify-write can interleave."""
        with Isolated() as iso:
            self.new_run(iso.home)
            path = note_path(iso.home)
            before = read_text(path)
            with open(os.path.join(ledger(iso.home), ".fo-lock"), "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                proc = subprocess.Popen([sys.executable, "-I", FO, "lessons", "run-time", RUN, "--stage", "fix",
                                         "--seconds", "2"], cwd=iso.home, env=clean_env(iso.home),
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    time.sleep(1.5)
                    self.assertIsNone(proc.poll(), "run-time did not wait for the folder lock")
                    self.assertEqual(read_text(path), before)
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)
                out, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, err)
            self.assertEqual(data_rows(read_text(path)), ["| fix | 2 |  |"])

    def test_help_documents_stages_and_example(self):
        with Isolated() as iso:
            p = run_fo(iso.home, "lessons", "run-time", "--help")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(p.stdout.startswith("usage: fo.py lessons run-time"), p.stdout)
            for s in STAGES:
                self.assertIn(s, p.stdout)
            self.assertIn("slowest stage", p.stdout)
            self.assertEqual(p.stdout.count("lessons run-time 2026-11-20-demo-cache --stage"), 3)
            self.assertIn("run-time", run_fo(iso.home, "lessons", "--help").stdout)
            self.assertFalse(os.path.exists(os.path.join(iso.home, ".local")), "help did work")


if __name__ == "__main__":
    unittest.main()
