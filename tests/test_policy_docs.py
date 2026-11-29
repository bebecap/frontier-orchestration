"""The docs of the policy profiles say what fo_policy does: the profile table is the one that
fo_policy.markdown_table() renders, and SKILL.md tells the agent the review-loop steps."""

from __future__ import annotations

import os
import re
import unittest

from helpers import ROOT, SKILL, read_text

import fo_policy


class Docs(unittest.TestCase):
    HEADER = "| knob | cheap | fast | frontier |"

    def test_docs_table_equals_code(self):
        table = fo_policy.markdown_table()
        self.assertTrue(table.startswith(self.HEADER + "\n"))
        for rel in ("docs/cost.md", "skills/frontier-orchestration/references/pipeline.md"):
            with self.subTest(path=rel):
                self.assertIn(table, read_text(os.path.join(ROOT, rel)))
        for d, dirs, files in os.walk(ROOT):
            dirs[:] = [x for x in dirs if x not in (".git", "node_modules", ".claude")]
            for name in files:
                if name.endswith(".md"):
                    text = read_text(os.path.join(d, name))
                    if self.HEADER in text:
                        with self.subTest(path=os.path.join(d, name)):
                            self.assertIn(table, text)

    def test_skill_md_names_policy_steps(self):
        text = read_text(os.path.join(SKILL, "SKILL.md"))
        sec = re.search(r"(?ms)^## 8\..*?(?=^## |\Z)", text).group(0)
        for word in ("fo.py policy", "--round", "fo.py triage", "fix now", "deferred", "--over-cap"):
            self.assertIn(word, sec)
        self.assertNotIn("budget rounds by change kind", text)

    def test_docs_name_the_commands(self):
        for rel in ("llms.txt", "README.md", "CHANGELOG.md", "skills/frontier-orchestration/references/providers.md",
                    "docs/install.md", "docs/telemetry.md"):
            text = read_text(os.path.join(ROOT, rel))
            with self.subTest(path=rel):
                self.assertTrue("policy" in text and ("triage" in text or rel.endswith("install.md")), rel)
        self.assertIn("FO_PROFILE", read_text(os.path.join(ROOT, "docs", "install.md")))
        self.assertIn("schema 6", read_text(os.path.join(ROOT, "docs", "telemetry.md")))


    # ---------- ruling R6'': one profile per loop, one way to run a review ----------

    LOOPS = (("README.md", "## For agents", "## Update and uninstall"),
             ("skills/frontier-orchestration/SKILL.md", "**Code ship-gate loop:**", "## 9."),
             ("skills/frontier-orchestration/references/pipeline.md", "## Code ship-gate loop", "## Policy profiles"),
             ("skills/frontier-orchestration/references/pipeline.md", "## Parallel feature graph",
              "Research behind the shape"))

    def loops(self):
        for rel, start, end in self.LOOPS:
            text = read_text(os.path.join(ROOT, rel))
            yield rel, text[text.index(start):text.index(end, text.index(start))]

    def test_a_loop_sets_the_profile_once_and_reviews_through_fo_review(self):
        command = re.compile(r"(?:fo\.py|\bFO) (?:route|review|triage|lessons run-round)\b[^\n`]*--profile")
        ask = re.compile(r"(?:fo\.py|\bFO) ask (?:codex|gemini|claude)")
        for rel, recipe in self.loops():
            with self.subTest(path=rel, recipe=recipe[:30]):
                self.assertEqual(command.findall(recipe), [])  # no --profile on a command inside a loop
                self.assertEqual(ask.findall(recipe), [])  # no review packet through fo.py ask
                self.assertIn("fo.py review" if "FO review" not in recipe else "FO review", recipe)
        for rel, recipe in list(self.loops())[:3]:  # the three loops that start with the setup steps
            with self.subTest(path=rel):
                self.assertIn("config set policy.profile P", recipe)
                self.assertIn("FO_PROFILE=P", recipe)
        # Every command line in the repo docs that runs a round (--round N) passes no --profile.
        for d, dirs, files in os.walk(ROOT):
            dirs[:] = [x for x in dirs if x not in (".git", "node_modules", ".claude", "tests")]
            for name in files:
                if name.endswith(".md") and name != "CHANGELOG.md":
                    for line in read_text(os.path.join(d, name)).splitlines():
                        if ("--round N" in line or "--round 1" in line) and \
                                re.search(r"(?:fo\.py|\bFO) (?:route|review|triage|lessons run-round)\b", line):
                            with self.subTest(path=os.path.join(d, name), line=line):
                                self.assertNotIn("--profile", line)

    def test_help_says_the_profile_flag_is_for_a_one_off_call(self):
        from fo import HELP
        for cmd in ("route", "review", "triage"):
            with self.subTest(command=cmd):
                self.assertIn("for a one-off call: a loop sets the profile once (config or FO_PROFILE)", HELP[cmd])
        self.assertIn("fo.py ask does not", HELP["triage"])

    def test_the_rules_use_the_route_count_and_the_triage_stop(self):
        rules = " ".join(read_text(os.path.join(SKILL, "references", "rules.md")).split())
        self.assertNotIn("Run two vendors blind on the same packet at every ship gate", rules)
        self.assertNotIn("Stop when a round finds only documentation-level items", rules)
        self.assertIn("Stop when triage gives an empty `fix now` list and every reviewer of the round approves "
                      "the same commit.", rules)
        self.assertGreaterEqual(rules.count("the `reviewers` value of the route or `fo.py policy`"), 2)

    def test_the_docs_state_the_cost_of_a_capped_route(self):
        for rel in ("docs/cost.md", "skills/frontier-orchestration/references/pipeline.md", "CHANGELOG.md"):
            text = " ".join(read_text(os.path.join(ROOT, rel)).split())
            with self.subTest(path=rel):
                self.assertIn("up to two more questions per task", text)
                self.assertRegex(text, r"[Nn]o second request,? and no added round trip|No second request, no added "
                                       r"round trip|no second request and no added round trip")
                self.assertNotIn("exact id; a model of", text)
                self.assertNotIn("a second request (the choice over", text)


if __name__ == "__main__":
    unittest.main()
