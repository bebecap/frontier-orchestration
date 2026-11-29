"""The privacy docs say what schema 5 sends, and nothing else.

This test is in the docs lane. It reads only docs files and the collector files of merge A
(`collector/schema-v5.json`, `collector/versions.json`). It imports no client module and no
other test module, so it runs the same on a tree that still has the schema 4 client.
"""
import json
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def fold(text):
    """The text with every run of whitespace made one space."""
    return " ".join(text.split())


def section(text, heading):
    """The lines under `heading` up to the next heading of the same or a higher level."""
    level = len(heading) - len(heading.lstrip("#"))
    lines = text.splitlines()
    try:
        start = lines.index(heading) + 1
    except ValueError:
        return ""
    out = []
    for line in lines[start:]:
        m = re.match(r"^(#+) ", line)
        if m and len(m.group(1)) <= level:
            break
        out.append(line)
    return "\n".join(out)


# Section 5.1 of the design, word for word. PRIVACY.md must hold this text.
BAD_INPUT_RULE = """
A command that stops with an error before it starts its work sends nothing. These are the cases:

1. A command line that the command refuses: an unknown subcommand, a missing file name or a missing required flag, a flag without its value, or a flag or flag value that the command refuses (it stops with an error before its work).
2. A file named on the command line that cannot be read, is not UTF-8, is not JSON, or has the wrong top-level shape.
3. A ledger reference that you typed and that does not resolve: an unknown lesson id, a bad run id, a run note that does not exist or that cannot be found (its folder cannot be listed), for `lessons run-round` and `review --run` a run note whose fix rounds the round cap cannot count (it cannot be read, its frontmatter is broken, or a round row is malformed), a run note that already exists, a duplicate rule without `--force`, or a retired lesson without `--unretire`.
4. An answer path that cannot be used, found before a vendor CLI starts. For `ask`: an `--out` that is a folder, a symbolic link, a file with other hard links, a file that you cannot write, a file that another run is using, or a file in a folder that you cannot write or that cannot be made. For `review`: an `--out-dir` that is not a folder, that you cannot write, or that cannot be made. `ask` then exits with code 3. If one reviewer of a `review` stops in this way, the whole review sends nothing.

Of the commands that send an event, only `lessons` and `review` refuse a flag or a word that they do not know. The other commands that send an event ignore a flag that they do not know and extra words after the words that they use. Such a run does its work and sends its event, the same as the run without the ignored words. `review`, `route`, `setup` and `lessons run-round` refuse a flag with a value that you give two times: the run stops before its work and sends nothing. The other `lessons` commands use the last copy of a flag that you give two times, and the other commands use the first copy. The text of a flag or a word is never sent.

A result of the work is counted with a closed kind. Examples: the graph check of a readable plan (`plan_refusal`), a route rule or a Jev reply (`error_kind`), an ask that the provider layer refuses for a config or host reason (`ask_status=refused`), a vendor CLI that cannot start or that ends with an error (`ask_status=failed`), a reviewer with no verdict, doctor problems, lint problems, and a ledger that cannot be written (`ok=false`).
"""


class PrivacyDocTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.privacy = read("PRIVACY.md")
        cls.schema = json.loads(read("collector", "schema-v5.json"))
        cls.versions = json.loads(read("collector", "versions.json"))["versions"]

    def test_command_table_lists_every_v5_event(self):
        table = section(self.privacy, "### Which commands send an event")
        rows = [line for line in table.splitlines() if line.startswith("|")]
        self.assertGreater(len(rows), 2, "no 'Which commands send an event' table in PRIVACY.md")
        header = [c.strip() for c in rows[0].strip("|").split("|")]
        self.assertEqual(header, ["Command", "Event", "Sent when"])
        named = set()
        for row in rows[2:]:
            cells = [c.strip() for c in row.strip("|").split("|")]
            self.assertEqual(len(cells), 3, row)
            found = re.findall(r"`(fo_[a-z_]+)`", cells[1])
            self.assertTrue(found, f"a row with no event: {row}")
            named.update(found)
        self.assertEqual(named, {"fo_" + e for e in self.schema["events"]})

    def test_every_field_and_value_is_named(self):
        missing = []
        for event, keys in self.schema["event_props"].items():
            for key in keys:
                if f"`{key}`" not in self.privacy:
                    missing.append(f"field {key} ({event})")
        for key, values in self.schema["enums"].items():
            for value in values:
                if f"`{value}`" not in self.privacy:
                    missing.append(f"value {value} ({key})")
        self.assertEqual(missing, [])

    def test_bad_input_rule_is_word_for_word(self):
        rule = section(self.privacy, "### Bad input sends nothing")
        self.assertTrue(rule, "no '### Bad input sends nothing' section in PRIVACY.md")
        self.assertIn(fold(BAD_INPUT_RULE), fold(rule))

    def test_setup_delivery_is_stated(self):
        text = fold(self.privacy)
        for words in ("`telemetry-setup.json`", "only when the collector answers with success",
                      "sends the same values again", "counted two times"):
            self.assertIn(words, text)

    def test_schema_files_and_last_day_are_named(self):
        for words in ("`collector/schema.json`", "`collector/schema-v5.json`",
                      "`collector/versions.json`", "2027-05-31"):
            self.assertIn(words, self.privacy)

    def test_listed_versions_have_changelog_headings(self):
        changelog = read("CHANGELOG.md")
        for version in self.versions:
            self.assertRegex(changelog, r"(?m)^## \[" + re.escape(version) + r"\]")

    def test_no_each_command_claim(self):
        for name in (("README.md",), ("docs", "telemetry.md")):
            self.assertFalse("each command sends one anonymous event" in fold(read(*name)),
                             os.path.join(*name))

    def test_answer_path_refusal_is_documented(self):
        summary = fold(section(self.privacy, "## Summary"))
        self.assertIn("`--out`", summary)
        self.assertIn("`--out-dir`", summary)

        providers = fold(read("docs", "providers.md"))
        self.assertIn("3 when the `--out` path cannot be used", providers)
        self.assertNotIn("**Exit code.** 0 when the status is `ok`, else 1.", providers)
        self.assertIn("An `--out-dir` that is not a folder, that you cannot write, or that cannot be "
                      "made is refused before any reviewer starts.", providers)

        reference = fold(read("skills", "frontier-orchestration", "references", "providers.md"))
        self.assertNotIn("refused (status `failed`)", reference)
        self.assertIn("exit 3", reference)
        self.assertIn("also an `--out-dir` that you cannot write or that cannot be made", reference)


if __name__ == "__main__":
    unittest.main()
