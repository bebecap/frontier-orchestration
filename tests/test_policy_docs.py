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



if __name__ == "__main__":
    unittest.main()
