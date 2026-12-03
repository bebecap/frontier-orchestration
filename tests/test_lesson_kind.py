"""The lesson kind: `lessons add` refuses a kind outside KINDS, also with --force, and writes
nothing; a hand-written file with a bad kind is reported by lint; reinforce keeps the kind it
reads (no rewrite of existing notes); the add help names every kind."""

from __future__ import annotations

import os
import unittest

from helpers import Isolated, read_text, run_fo

import fo_lessons

KINDS = ["routing", "reviewer-prior", "review-loop", "fix-design", "verification", "estimating", "scheduling",
         "harness", "release"]
RUN = "2026-11-20-demo-kind"
DEBUG = "telemetry debug (not sent): "


def ledger(home: str) -> str:
    return os.path.join(home, ".local", "share", "frontier-orchestration", "ledger")


def tree(root: str) -> dict:
    out = {}
    for d, _, files in os.walk(root):
        for n in files:
            p = os.path.join(d, n)
            out[os.path.relpath(p, root)] = read_text(p)
    return out


class LessonKind(unittest.TestCase):
    def fo(self, home, *args, **kw):
        return run_fo(home, "lessons", *args, **kw)

    def new_run(self, home, run=RUN):
        p = self.fo(home, "run-new", "--id", run, "--project", "demo", "--artefact", "code", "--title", "t")
        self.assertEqual(p.returncode, 0, p.stderr)

    def add(self, home, kind, *extra, **kw):
        return self.fo(home, "add", "--slug", "s", "--rule", "Check the sum twice.", "--why", "w", "--kind", kind,
                       "--tags", "x", "--run", RUN, "--evidence", "e", *extra, **kw)

    def refused(self, *extra):
        with Isolated() as iso:
            self.new_run(iso.home)
            before = tree(ledger(iso.home))
            p = self.add(iso.home, "orchestration", *extra, env_extra={"FO_TELEMETRY_DEBUG": "1"})
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertEqual(p.stderr.strip(), f"--kind must be one of {fo_lessons.KINDS}")
            self.assertNotIn(DEBUG, p.stderr, "a refusal sent an event")
            self.assertEqual(p.stdout, "")
            self.assertEqual(tree(ledger(iso.home)), before, "a refused add changed the ledger")
            self.assertFalse(os.listdir(os.path.join(ledger(iso.home), "lessons"))
                             if os.path.isdir(os.path.join(ledger(iso.home), "lessons")) else [])

    def test_add_refuses_a_kind_outside_the_list(self):
        self.refused()

    def test_add_force_does_not_skip_the_kind_check(self):
        self.refused("--force")

    def hand_written(self, home) -> str:
        """A valid lesson, then its kind changed by hand to one outside the list."""
        self.new_run(home)
        p = self.add(home, "routing")
        self.assertEqual(p.returncode, 0, p.stderr)
        path = p.stdout.split()[1]
        text = read_text(path)
        self.assertIn('kind: "routing"\n', text)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text.replace('kind: "routing"\n', 'kind: "orchestration"\n'))
        return path

    def test_lint_reports_a_hand_written_bad_kind(self):
        with Isolated() as iso:
            self.hand_written(iso.home)
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 1, p.stdout)
            self.assertIn("FO-L001: bad kind orchestration", p.stdout)
            self.assertIn("1 lessons, 1 problem(s)", p.stdout)

    def test_reinforce_keeps_a_bad_kind(self):
        with Isolated() as iso:
            path = self.hand_written(iso.home)
            self.new_run(iso.home, "2026-11-21-demo-kind")
            p = self.fo(iso.home, "reinforce", "FO-L001", "--run", "2026-11-21-demo-kind", "--evidence", "again")
            self.assertEqual(p.returncode, 0, p.stderr)
            text = read_text(path)
            self.assertIn('kind: "orchestration"\n', text)
            self.assertIn("again", text)
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 1, p.stdout)
            self.assertIn("FO-L001: bad kind orchestration", p.stdout)

    def test_add_help_lists_every_kind(self):
        with Isolated() as iso:
            p = self.fo(iso.home, "add", "--help")
            self.assertEqual(p.returncode, 0, p.stderr)
            text = " ".join(p.stdout.split()).replace("- ", "-")  # argparse may wrap after a hyphen
            self.assertIn("one of: " + ", ".join(KINDS), text)

    def test_the_kinds_are_pinned(self):
        """A literal list: dropping or renaming a kind must turn this test red."""
        self.assertEqual(fo_lessons.KINDS, KINDS)


if __name__ == "__main__":
    unittest.main()
