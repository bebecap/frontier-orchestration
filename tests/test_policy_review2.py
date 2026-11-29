"""Cross-vendor review round 2 of the policy change: one rule per mechanism (rulings R1 to R7).

Each test states a RULE and checks it over many inputs, not only the reported case. The round 2
inputs of the reviewers are in the tables. Vendor CLIs are fake shell scripts; the judge is a real
local HTTP server; no test calls a real vendor.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import random
import re
import subprocess
import sys
import unittest

from helpers import FO, ROOT, SKILL, Isolated, Server, read_json, read_text, run_fo
from test_policy import (CONFIG, RUN, LedgerBase, ReviewBox, answer, events, jev_settings, pol, roster, run_dbg,
                         write_config)

import fo_policy
import fo_route

BACKSTOP = fo_policy.BACKSTOP


def home_tree(root: str) -> str:
    """sha256 over every path (files and folders) under root and each file's bytes."""
    h = hashlib.sha256()
    for d, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(dirs):
            h.update(os.path.relpath(os.path.join(d, name), root).encode() + b"/\0")
        for name in sorted(files):
            p = os.path.join(d, name)
            h.update(os.path.relpath(p, root).encode() + b"\0")
            with open(p, "rb") as f:
                h.update(hashlib.sha256(f.read()).digest())
    return h.hexdigest()


def tri(files, profile="frontier", round_n=None, **knobs) -> dict:
    """triage over [(reviewer, text)]."""
    return fo_policy.triage([{"file": f"{r}.md", "reviewer": r, "read": True, "text": t, "reason": None}
                             for r, t in files], pol(profile, **knobs), round_n)


# ---------- R1: the triage contract ----------

LEADS = ["", "- ", "* ", "+ ", "> ", "1. ", "### ", "| ", "**", "__", "`", "- [ ] ", "  ", "> - "]
PROSE = ["- [BLOCKER] auth.py:12 bypasses authorization", "- [**BLOCKER**]: b.py:2 loses writes",
         "BLOCKER: b.py:2 loses writes", "Also: FINDING | blocker | introduced | b.py:2 | lost writes",
         "Also: finding | blocker | introduced | b.py:2 | lost writes", "FINDINGS | blocker | introduced | b.py:2 | x",
         "Finding: the cache is wrong", "The finding at line 9 is a nit.", "Final: VERDICT | request_changes",
         "VERDICT: request_changes", "Verdict - approve", "No further findings.", "**High**: the key is wrong",
         "[critical] | x", "I think this needs changes.", ""]
TITLES = ["nit", "the finding is wrong", "verdict: request_changes", "Display request_changes",
          "see src/finding.py and src/verdict.py", "FINDING word in lower: finding | x", "a | b | c"]


class R1Contract(unittest.TestCase):
    def test_backstop_and_origin_invariants_hold_for_generated_answers(self):
        """For decorated, prose and mixed answers from 1 to 3 reviewers, under every profile and
        round: a file whose verdict is request_changes gives at least one fix-now item of its own,
        a pre-existing item is never in fix now, and an introduced item at or above the floor is."""
        rng = random.Random(20261129)
        sev, org = fo_policy.SEVERITIES, fo_policy.ORIGINS

        def label(lead):
            s, o = rng.choice(sev), rng.choice(org)
            loc = rng.choice(["a.py:1", "src/finding.py:12", "src/verdict.py:9", "b.py:2", "./c.py:3"])
            return f"{lead}FINDING | {s} | {o} | {loc} | {rng.choice(TITLES)}", (s, o)

        def verdict():
            return rng.choice(["VERDICT | approve", "VERDICT | request_changes", "**VERDICT** | approve",
                               "| VERDICT | request_changes |", "VERDICT | maybe", "", "VERDICT | approve"])

        n = 0
        for _ in range(3000):
            files = []
            for k in range(rng.randint(1, 3)):
                lines = []
                for _ in range(rng.randint(0, 5)):
                    lines.append(label(rng.choice(LEADS))[0] if rng.random() < 0.6 else rng.choice(PROSE))
                lines.insert(rng.randint(0, len(lines)), verdict())
                if rng.random() < 0.3:
                    lines.append(verdict())
                files.append((f"r{k}", answer(*lines)))
            profile = rng.choice(fo_policy.PROFILES_ORDER)
            round_n = rng.choice([None, 1, 2, 3, 6, 9])
            d = tri(files, profile, round_n)
            floor = d["fix_floor"]
            for row in d["files"]:
                if row["verdict"] == "request_changes":
                    n += 1
                    mine = [i for i in d["fix_now"] if row["reviewer"] in i["reviewers"]]
                    self.assertTrue(mine, f"request_changes with empty fix now: {files} ({profile}, {round_n})")
            self.assertEqual([i for i in d["fix_now"] if i["origin"] == "pre-existing"], [])
            for i in d["owner_decision"]:
                self.assertEqual(i["origin"], "pre-existing")
                self.assertIn(i["severity"], ("blocker", "high"))
            for i in d["deferred"]:
                self.assertTrue(i["origin"] == "pre-existing" or
                                fo_policy.SEV_RANK[i["severity"]] < fo_policy.SEV_RANK[floor], i)
        self.assertGreater(n, 2000)

    def test_a_label_line_parses_under_every_markdown_lead(self):
        for lead, title in itertools.product(LEADS, TITLES):
            with self.subTest(lead=lead, title=title):
                text = answer(f"{lead}FINDING | blocker | introduced | src/app.py:12 | {title}", "VERDICT | approve")
                d = tri([("a", text)])
                self.assertEqual([(i["severity"], i["line"], i["unlabelled"]) for i in d["fix_now"]],
                                 [("blocker", 12, False)])
                self.assertEqual(d["files"][0]["verdict"], "approve")  # a title never changes the verdict

    def test_prose_is_never_parsed(self):
        for line in PROSE:
            with self.subTest(line=line):
                d = tri([("a", answer("FINDING | low | introduced | a.py:1 | nit", line, "VERDICT | approve"))])
                approve = not line.lower().startswith(("verdict |", "| verdict"))
                self.assertEqual(d["files"][0]["verdict"], "approve" if approve else "request_changes")
                self.assertEqual((d["fix_now"], d["unlabelled"]), ([], 0))
                self.assertEqual([i["line"] for i in d["deferred"]], [1])

    def test_a_second_label_in_a_title_makes_the_line_unlabelled(self):
        for title in ("nit FINDING | blocker | introduced | b.py:2 | data loss", "nit | FINDING | x",
                      "nit FINDING|HIGH|introduced|b.py:2|y", "x | FINDING | low"):
            with self.subTest(title=title):
                d = tri([("a", answer(f"FINDING | low | introduced | a.py:1 | {title}", "VERDICT | approve"))])
                self.assertEqual([i["reason"] for i in d["fix_now"]],
                                 ["FINDING line does not parse: a second label in the title"])
        for title in ("finding | blocker | lower case", "FINDING alone", "see FINDING.md | the doc"):
            with self.subTest(title=title):
                d = tri([("a", answer(f"FINDING | low | introduced | a.py:1 | {title}", "VERDICT | approve"))])
                self.assertEqual((d["fix_now"], [i["title"] for i in d["deferred"]]), ([], [title]))

    def test_the_template_echo_is_ignored(self):
        for lead in ("", "- ", "`"):
            d = tri([("a", answer(lead + fo_policy.TEMPLATE_LINES[0], "VERDICT | approve"))])
            self.assertEqual((d["fix_now"], d["unlabelled"], d["files"][0]["verdict"]), ([], 0, "approve"))

    def test_merge_keeps_origins_apart_and_never_raises(self):
        """Same file:line merges only with the same origin; severity is the highest that one
        reviewer gave for that origin; every distinct title is kept."""
        rng = random.Random(7)
        for _ in range(400):
            items = [(rng.choice(fo_policy.SEVERITIES), rng.choice(fo_policy.ORIGINS), rng.choice(["t1", "t2", "t3"]))
                     for _ in range(rng.randint(1, 6))]
            files = [(f"r{k}", answer(f"FINDING | {s} | {o} | app.py:4 | {t}", "VERDICT | approve"))
                     for k, (s, o, t) in enumerate(items)]
            d = tri(files)
            got = d["fix_now"] + d["owner_decision"] + d["deferred"]
            self.assertEqual(sorted(i["origin"] for i in got), sorted(set(o for _, o, _ in items)))
            for i in got:
                mine = [x for x in items if x[1] == i["origin"]]
                self.assertEqual(i["severity"], max((x[0] for x in mine), key=fo_policy.SEV_RANK.get))
                self.assertEqual(sorted(i["titles"]), sorted(set(x[2] for x in mine)))

    def test_round2_triage_inputs(self):
        low = "FINDING | low | introduced | a.py:1 | nit"
        cases = [  # (reviewer input, fix now reasons or locations, verdict)
            ("S1", [low, "- [BLOCKER] auth.py:12 bypasses authorization", "VERDICT | request_changes"],
             [BACKSTOP], "request_changes"),
            ("A2", [low, "- [**BLOCKER**]: b.py:2 loses writes", "VERDICT | request_changes"],
             [BACKSTOP], "request_changes"),
            ("S11", ["FINDING | low | introduced | src/finding.py:12 | t", "VERDICT | approve"], [], "approve"),
            ("A3", ["FINDING | low | introduced | src/verdict.py:9 | Display request_changes", "VERDICT | approve"],
             [], "approve"),
            ("A4", [fo_policy.TEMPLATE_LINES[0], "VERDICT | approve"], [], "approve"),
        ]
        for tag, lines, want, verdict in cases:
            with self.subTest(finding=tag):
                d = tri([("a", answer(*lines))])
                self.assertEqual(([i["reason"] for i in d["fix_now"]], d["files"][0]["verdict"]), (want, verdict))
        d = tri([("a", answer("FINDING | high | pre-existing | core.py:1 | old", "VERDICT | request_changes"))])
        self.assertEqual(([i["reason"] for i in d["fix_now"]], [i["file"] for i in d["owner_decision"]]),
                         ([BACKSTOP], ["core.py"]))  # S10
        d = tri([("a", answer("FINDING | low | introduced | app.py:4 | a", "FINDING | medium | pre-existing | app.py:4 | b",
                              "VERDICT | request_changes"))])
        self.assertEqual([(i["severity"], i["origin"]) for i in d["deferred"]],
                         [("low", "introduced"), ("medium", "pre-existing")])  # A11: no merge into fix now
        self.assertEqual([i["reason"] for i in d["fix_now"]], [BACKSTOP])

    def test_triage_text_and_json_have_the_owner_decision_list(self):
        with Isolated() as iso:
            path = os.path.join(iso.home, "a.md")
            with open(path, "w", encoding="utf-8") as f:
                f.write(answer("FINDING | high | pre-existing | core.py:1 | old", "VERDICT | approve"))
            p = run_fo(iso.home, "triage", path)
            self.assertIn("owner decision (1):", p.stdout.splitlines())
            self.assertIn("  1. high pre-existing core.py:1  old  [a]", p.stdout.splitlines())
            d = json.loads(run_fo(iso.home, "triage", path, "--json").stdout)
            self.assertEqual([i["title"] for i in d["owner_decision"]], ["old"])


# ---------- R2: one argument rule ----------

ANSWER = "FINDING | high | introduced | a.py:1 | t\nVERDICT | request_changes\n"
SETUP = ("setup", "--non-interactive", "--jev", "off", "--providers", "claude", "--telemetry", "no")


def run_in(box, *argv, env=None):
    """Any fo.py command in a ReviewBox (its fake codex CLI is on PATH)."""
    return subprocess.run([sys.executable, "-I", FO, *argv], capture_output=True, text=True, cwd=box.home,
                          env={**box.env, **(env or {})}, timeout=120)


def bad_table(flag: str, good: str) -> list:
    """The same bad-argument patterns for every command: (name, the arguments to add)."""
    return [("twice", [flag, good, flag, good]), ("twice, = form", [f"{flag}={good}", flag, good]),
            ("missing", [flag]), ("blank", [flag, ""]), ("spaces", [flag, "   "]), ("next flag", [flag, "--json"]),
            ("next flag, spaces", [flag, " --json"]), ("next flag, = form", [f"{flag}=--json"]),
            ("= form, blank", [f"{flag}="]), ("= form, flag", [f"{flag}=--round=7"])]


class R2OneArgumentRule(unittest.TestCase):
    COMMANDS = [  # (name, argv before the flag, the flag, a good value, argv after)
        ("route", ["route", "--demo"], "--profile", "cheap", ["--json"]),
        ("review", ["review", "--reviewers", "codex:m1", "--prompt", "x"], "--round", "9", []),
        ("policy", ["policy"], "--profile", "cheap", ["--json"]),
        ("triage", ["triage", "a.md"], "--round", "2", ["--json"]),
        ("setup", list(SETUP), "--max-rounds", "4", []),
        ("run-round", ["lessons", "run-round", RUN, "--round", "2", "--reviewer", "codex", "--verdict",
                       "request_changes", "--cause", "fix_regression"], "--note", "hello", []),
    ]

    def prepare(self, home):
        with open(os.path.join(home, "a.md"), "w", encoding="utf-8") as f:
            f.write(ANSWER)
        p = run_fo(home, "lessons", "run-new", "--id", RUN, "--project", "demo", "--artefact", "code", "--title", "t")
        self.assertEqual(p.returncode, 0, p.stderr)
        p = run_fo(home, "lessons", "run-round", RUN, "--round", "1", "--reviewer", "codex", "--verdict",
                   "request_changes", "--cause", "first_review")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_the_same_bad_argument_table_is_refused_by_every_command(self):
        with ReviewBox() as box:
            home = box.home
            self.prepare(home)
            for name, head, flag, good, tail in self.COMMANDS:
                for case, extra in bad_table(flag, good) + [("leading --", ["--", flag, good])]:
                    argv = head + extra + tail if case != "leading --" else [head[0], "--"] + head[1:] + extra[1:] + tail
                    with self.subTest(command=name, case=case):
                        before = home_tree(home)
                        p = run_in(box, *argv, env={"FO_TELEMETRY_DEBUG": "1"})
                        self.assertNotEqual(p.returncode, 0, (argv, p.stdout))
                        self.assertEqual(events(p.stderr), [], argv)
                        self.assertFalse(box.ran(), argv)
                        self.assertEqual(home_tree(home), before, argv)
                        self.assertNotIn("Traceback", p.stderr)

    def test_equals_form_is_read_as_the_space_form_by_every_command(self):
        for name, head, flag, good, tail in self.COMMANDS:
            outs = []
            for extra in ([flag, good], [f"{flag}={good}"]):
                with ReviewBox() as box:
                    self.prepare(box.home)
                    p = run_in(box, *(head + extra + tail))
                    outs.append((p.returncode, p.stdout.replace(box.home, "~"), p.stderr.replace(box.home, "~"),
                                 box.ran()))
            with self.subTest(command=name):
                self.assertEqual(outs[0], outs[1])
                self.assertFalse(outs[0][3])  # review: round 9 is a STOP; no other command starts a reviewer

    def test_round2_argument_inputs(self):
        with ReviewBox() as box:
            with open(os.path.join(box.home, "README.md"), "w", encoding="utf-8") as f:
                f.write("review this\n")
            p = box.run("--reviewers", "codex", "--prompt", "--round=7", "--prompt-file", "README.md")  # S2
            self.assertEqual((p.returncode, p.stderr.strip(), box.ran()), (1, "review refused: --prompt needs a value",
                                                                          False))
            p = box.run("--reviewers", "codex", "--prompt", "x", "--round", "7", "--over-cap", " --json")  # A19
            self.assertEqual((p.returncode, p.stderr.strip(), box.ran()),
                             (1, "review refused: --over-cap needs a value", False))
        with Isolated() as iso:  # A18
            p = run_fo(iso.home, *SETUP, "--max-rounds", "50", "--max-rounds", "--fix-floor", "high")
            self.assertEqual((p.returncode, p.stderr.strip()), (1, "--max-rounds needs a value"))
            self.assertFalse(os.path.exists(os.path.join(iso.home, CONFIG)))

    def test_no_command_keeps_its_own_flag_value_rule(self):
        scripts = os.path.join(SKILL, "scripts")
        for name in ("fo.py", "fo_review.py", "fo_lessons.py", "fo_policy.py"):
            src = read_text(os.path.join(scripts, name))
            with self.subTest(file=name):
                for old in ("flag_value_problem", "take_flag", "policy_args", "POLICY_FLAGS", "is not read; give"):
                    self.assertNotIn(old, src)
        src = read_text(os.path.join(scripts, "fo.py"))
        for cmd in ("cmd_route", "cmd_policy", "cmd_triage", "cmd_setup"):
            body = re.search(rf"(?ms)^def {cmd}\(.*?(?=^def )", src).group(0)
            with self.subTest(command=cmd):
                self.assertIn("fo_args.parse(", body)
                self.assertNotRegex(body, r"\bflag\(args")
                self.assertNotRegex(body, r"\bargs\[[0-9i]")


# ---------- R3: refuse first, then touch state ----------

class R3RefuseFirst(LedgerBase):
    def assert_untouched(self, home, argv, env=None, code=1, start=None):
        """code None: any refusal (argparse exits 2 on some Python versions)."""
        before = home_tree(home)
        p = run_dbg(home, *argv, env=env)
        if code is None:
            self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        else:
            self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        self.assertEqual(events(p.stderr), [], argv)
        self.assertEqual(home_tree(home), before, argv)
        if start:
            self.assertTrue((p.stdout + p.stderr).lstrip().startswith(start) or start in p.stderr, p.stdout + p.stderr)
        return p

    def rounds(self, home, upto, env=None):
        self.new_run(home)
        for n in range(1, upto + 1):
            self.round(home, n, env=env)

    def test_run_round_new_row_above_the_cap(self):
        with Isolated() as iso:
            self.rounds(iso.home, 6)
            self.assert_untouched(iso.home, ["lessons", "run-round", RUN, "--round", "7", "--reviewer", "codex",
                                             "--verdict", "approve", "--cause", "fix_regression"], start="STOP: round 7")

    def test_run_round_with_a_missing_external_log(self):
        with Isolated() as iso:
            log = os.path.join(iso.home, "elsewhere", "log.md")
            self.assert_untouched(iso.home, ["lessons", "run-round", RUN, "--round", "7", "--reviewer", "codex",
                                             "--verdict", "approve", "--cause", "fix_regression"],
                                  env={"FO_LEDGER_LOG": log}, start="STOP: round 7")
            self.assertFalse(os.path.exists(os.path.join(iso.home, ".local")))

    def test_run_round_replace_without_a_reason(self):
        """S5 and A6: a reasonless --replace above the cap, with a missing external log or a deleted
        log in the ledger: STOP before the lock, the vault check and the log."""
        with Isolated() as iso:
            self.rounds(iso.home, 4)
            cheap = {"FO_PROFILE": "cheap"}
            argv = ["lessons", "run-round", RUN, "--round", "4", "--reviewer", "codex", "--verdict",
                    "request_changes", "--cause", "fix_regression", "--replace"]
            self.assert_untouched(iso.home, argv, env={**cheap, "FO_LEDGER_LOG": os.path.join(iso.home, "x", "l.md")},
                                  start="STOP: round 4")
            os.remove(self.log(iso.home))
            os.remove(os.path.join(os.path.dirname(self.log(iso.home)), ".fo-lock"))
            self.assert_untouched(iso.home, argv, env=cheap, start="STOP: round 4")
            self.assertFalse(os.path.exists(self.log(iso.home)))

    def test_review_refusals(self):
        with ReviewBox(FO_TELEMETRY_DEBUG="1") as box:
            for argv in (("--round", "7"), ("--round", "7", "--over-cap", " "), ("--profile", "gold"),
                         ("--round", "0")):
                with self.subTest(argv=argv):
                    before = home_tree(box.home)
                    p = box.run("--reviewers", "codex:m1", "--prompt", "x", *argv)
                    self.assertEqual((p.returncode, events(p.stderr), box.ran()), (1, [], False))
                    self.assertEqual(home_tree(box.home), before)

    def test_bad_fo_profile_stops_every_command_that_reads_the_policy(self):
        typo = {"FO_PROFILE": "typo"}
        with Isolated() as iso:
            self.rounds(iso.home, 1)
            with open(os.path.join(iso.home, "a.md"), "w", encoding="utf-8") as f:
                f.write(ANSWER)
            for argv in (["route", "--demo"], ["route", "--check"], ["policy"], ["triage", "a.md"],
                         ["lessons", "rounds"], ["lessons", "run-round", RUN, "--round", "2", "--reviewer", "codex",
                                                 "--verdict", "approve", "--cause", "fix_regression"],
                         list(SETUP)):
                with self.subTest(argv=argv):
                    p = self.assert_untouched(iso.home, argv, env=typo)
                    self.assertIn("FO_PROFILE must be cheap, fast or frontier", p.stderr)
        with ReviewBox(FO_TELEMETRY_DEBUG="1", FO_PROFILE="typo") as box:
            p = box.run("--reviewers", "codex:m1", "--prompt", "x")
            self.assertEqual((p.returncode, events(p.stderr), box.ran()), (1, [], False))

    def test_doctor_with_a_bad_fo_profile_pings_nothing(self):
        """S6: doctor --live reads the policy before any check, ping or event."""
        with Isolated() as iso, Server(lambda path, body, h: (200, {"answers": {}})) as srv:
            p = run_dbg(iso.home, "doctor", "--live", env={"FO_PROFILE": "typo", "FO_JEV_BACKEND": "custom",
                                                            "FO_JEV_BASE_URL": srv.url})
            self.assertEqual((p.returncode, events(p.stderr), srv.requests), (1, [], []))
            self.assertTrue(p.stdout.startswith("FAIL policy: FO_PROFILE must be"), p.stdout)

    def test_a_valid_profile_flag_wins_over_a_bad_env_in_every_command_with_the_flag(self):
        typo = {"FO_PROFILE": "typo"}
        with Isolated() as iso:
            with open(os.path.join(iso.home, "a.md"), "w", encoding="utf-8") as f:
                f.write(ANSWER)
            for argv in (["route", "--demo", "--profile", "cheap"], ["policy", "--profile", "cheap"],
                         ["triage", "a.md", "--profile", "cheap"], list(SETUP) + ["--profile", "cheap"]):
                with self.subTest(argv=argv):
                    p = run_dbg(iso.home, *argv, env=typo)
                    self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(read_json(os.path.join(iso.home, CONFIG))["policy"], {"profile": "cheap"})  # S7, A17
        with ReviewBox(FO_PROFILE="typo") as box:
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--profile", "cheap")
            self.assertEqual((p.returncode, box.ran()), (0, True), p.stderr)

    def test_lessons_double_dash_cannot_skip_the_cap(self):
        """A1: the cap is read from the parsed subcommand; a bare -- is refused."""
        with Isolated() as iso:
            self.rounds(iso.home, 6)
            for argv in (["lessons", "--", "run-round", RUN], ["lessons", "run-round", "--", RUN],
                         ["lessons", "run-round", RUN, "--"]):
                with self.subTest(argv=argv):
                    self.assert_untouched(iso.home, argv + ["--round", "7", "--reviewer", "codex", "--verdict",
                                                            "approve", "--cause", "fix_regression"], code=None)


# ---------- R4: the over-cap reason is data ----------

# A run note as the base commit of this change (5eb77c4) wrote it: four rounds, and round 4 has the
# free-text note "over cap: owner declined" (written with --note, before any round cap existed).
BASE_NOTE = """---
type: "run"
id: "2026-11-20-demo-cache"
title: "t"
project: "demo"
artefact: "code"
status: "open"
tags: ["frontier-orchestration", "run", "demo"]
created: "2026-11-29"
updated: "2026-11-29"
---

# t

Project: [[demo]] · artefact: code

## Routing
| Role | Model (exact id reached) | Why |
|---|---|---|

## Rounds
| Round | Reviewer | Verdict | Cause | Findings | Held | Refuted | Introduced / pre-existing | Fix design given | Date | Note |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | codex | request_changes | first_review |  |  |  |  |  | 2026-11-29 |  |
| 2 | codex | request_changes | fix_regression |  |  |  |  |  | 2026-11-29 |  |
| 3 | codex | request_changes | fix_regression |  |  |  |  |  | 2026-11-29 |  |
| 4 | codex | request_changes | fix_regression |  |  |  |  |  | 2026-11-29 | over cap: owner declined |

## Timing
| Stage | Seconds | Note |
|---|---|---|

## What converged it

## What wasted rounds

## What slipped past every reviewer

## Priors that were wrong

## Lessons
"""


class R4ReasonIsData(LedgerBase):
    def base_note(self, home, text=BASE_NOTE):
        self.assertEqual(self.fo(home, "init").returncode, 0)
        with open(self.note(home), "w", encoding="utf-8") as f:
            f.write(text)

    def replace4(self, home, *extra, ok=True):
        return self.round(home, 4, "--replace", "--findings", "1", *extra, env={"FO_PROFILE": "cheap"}, ok=ok)

    def test_a_base_note_that_starts_with_over_cap_is_no_reason(self):
        with Isolated() as iso:
            self.base_note(iso.home)
            self.assertEqual(self.fo(iso.home, "lint").returncode, 0)
            d = json.loads(self.fo(iso.home, "rounds", "--json", env={"FO_PROFILE": "cheap"}).stdout)
            self.assertEqual((d["rounds"], d["rounds_over_cap"]), (4, 1))
            before = read_text(self.note(iso.home))
            p = self.replace4(iso.home, ok=False)  # S3, A5
            self.assertTrue(p.stderr.startswith("STOP: round 4 is above the round cap 3"), p.stderr)
            self.assertEqual(read_text(self.note(iso.home)), before)
            self.replace4(iso.home, "--over-cap", "owner said go")
            self.assertEqual(self.notes_of(iso.home)[-1], "[fo:over-cap] owner said go; over cap: owner declined")
            self.replace4(iso.home)  # the marker is kept: no reason needed again
            self.assertEqual(self.fo(iso.home, "lint").returncode, 0)

    def test_only_the_marker_at_the_start_counts(self):
        for note in ("over cap: x", "Over cap: x", "over-cap: x", "x [fo:over-cap] y", " [fo:over-cap]x",
                     "[fo:over-cap]x", "(over cap) x"):
            with self.subTest(note=note), Isolated() as iso:
                self.base_note(iso.home, BASE_NOTE.replace("over cap: owner declined", note))
                p = self.replace4(iso.home, ok=False)
                self.assertTrue(p.stderr.startswith("STOP: round 4"), p.stderr)
        with Isolated() as iso:
            self.base_note(iso.home, BASE_NOTE.replace("over cap: owner declined", "[fo:over-cap] owner ok"))
            self.replace4(iso.home)
            self.assertEqual(self.notes_of(iso.home)[-1], "[fo:over-cap] owner ok")

    def test_only_over_cap_writes_the_marker(self):
        with Isolated() as iso:
            self.base_note(iso.home)
            for text in ("[fo:over-cap] x", "[fo:over-cap]"):
                with self.subTest(note=text):
                    p = self.round(iso.home, 5, "--note", text, ok=False)
                    self.assertIn("--note must not start with '[fo:over-cap]'", p.stderr)
            self.round(iso.home, 5, "--note", "over cap: plain text is fine")


# ---------- R5: route with a cap gives one decision record ----------

def scripted(*replies):
    """A judge that answers request k with replies[k](body); an empty object after the last."""
    replies = list(replies)

    def reply(path, body, headers):
        answers = replies.pop(0)(body) if replies else {}
        return 200, {"model": body.get("model"), "answers": answers}

    return reply


def pick(stakes, choice, conf):
    return lambda body: {q: ({"noul": stakes} if v["type"] == "noul" else {"choice": choice, "confidence": conf})
                         for q, v in body["questions"].items()}


class R5OneRecord(unittest.TestCase):
    def jroute(self, cands, reply, profile, attrs=None):
        spec = {"tasks": {"t": {"candidates": cands, **(attrs or {})}}}
        with Isolated(), Server(reply) as srv:
            d = fo_route.route(spec, roster(), jev_settings(srv.url), policy=pol(profile))["t"]
            return d, srv.requests

    def test_a_first_reject_is_final_and_makes_no_second_request(self):
        cases = [  # (finding, candidates, stakes, first pick, its confidence, second reply)
            ("S4", ["opus", "sonnet"], 0.3, "haiku", 0.9, lambda b: {}),
            ("A7", ["fable", "opus"], 0.7, "sonnet", 0.9, None),
            ("A8", ["fable", "opus"], 0.7, "sonnet", 0.51, pick(0.7, "opus", 0.995)),
        ]
        for tag, cands, stakes, choice, conf, second in cases:
            for profile in fo_policy.PROFILES_ORDER:
                with self.subTest(finding=tag, profile=profile):
                    replies = [pick(stakes, choice, conf)] + ([second] if second else [])
                    d, reqs = self.jroute(cands, scripted(*replies), profile)
                    self.assertEqual((d["decision"], d["model"], d["confidence"], len(reqs)),
                                     ("REJECT", choice, conf, 1))

    def test_pick_confidence_and_why_come_from_one_request(self):
        # Request 1: a near-tie over every candidate (ESCALATE); request 2 (capped): opus, sure.
        d, reqs = self.jroute(["fable", "opus"], scripted(pick(0.7, "fable", 0.5), pick(0.7, "opus", 0.99)), "cheap")
        self.assertEqual(len(reqs), 2)
        self.assertEqual((d["model"], d["confidence"], d["decision"]), ("opus", 0.99, "ESCALATE"))
        self.assertTrue(d["why"].startswith("confidence 0.99 clears 0.8"), d["why"])
        self.assertIn("without the tier cap: ESCALATE", d["why"])
        self.assertNotIn("0.50", d["why"])

    def test_two_spellings_of_one_model_are_one_candidate(self):
        r = roster()
        exact = {mid: m["exact"] for mid, m in r.models.items() if isinstance(m.get("exact"), str)}
        self.assertGreaterEqual(len(exact), 4)
        others = [["sonnet"], ["gpt-6.1-sol", "terra"], ["opus", "haiku"], []]
        for (mid, spelled), rest, profile, stakes_attr in itertools.product(
                exact.items(), others, fo_policy.PROFILES_ORDER, ({"verifiable_by_code": "no"},
                                                                  {"verifiable_by_code": "FULLY"}, {})):
            a = [mid] + [x for x in rest if x != mid]
            b = [spelled] + [x for x in rest if x != mid]
            with self.subTest(model=mid, rest=rest, profile=profile, attrs=stakes_attr):
                ra = fo_route.route({"tasks": {"t": {"candidates": a, **stakes_attr}}}, r, {"backend": "off"},
                                    policy=pol(profile))
                rb = fo_route.route({"tasks": {"t": {"candidates": b, **stakes_attr}}}, r, {"backend": "off"},
                                    policy=pol(profile))
                self.assertEqual(ra, rb)
        # A9 and A10 (cheap, stakes 0.65): an exact id or an alias next to its roster id is one model.
        no = {"verifiable_by_code": "no"}
        for cands, want in ((["fable", "sonnet", "opus"], "opus"), (["fable", "sonnet", "claude-opus-5-5"], "opus"),
                            (["fable", "sol", "gpt-6.1-sol"], "gpt-6.1-sol"), (["fable", "claude-fable-5-2"], "fable")):
            with self.subTest(cands=cands):
                d = fo_route.route({"tasks": {"t": {"candidates": cands, **no}}}, r, {"backend": "off"},
                                   policy=pol("cheap"))["t"]
                self.assertEqual((d["model"], d["decision"], d["tied_with"]), (want, "act", []))
        # The judge path: one criterion per model, and a pick by its exact id is that candidate.
        d, reqs = self.jroute(["opus", "claude-opus-5-5", "sonnet"], scripted(pick(0.3, "claude-sonnet-5-5", 0.9)),
                              "frontier")
        self.assertEqual(list(reqs[0]["body"]["questions"]["route_t"]["criteria"]), ["opus", "sonnet"])
        self.assertEqual((d["model"], d["decision"]), ("sonnet", "act"))

    def test_route_check_still_rejects_an_exact_id(self):
        """Pre-existing residue (ruling R5, S14), unchanged here on purpose."""
        probs = fo_route.self_check({"tasks": {"t": {"candidates": ["claude-fable-5-2", "sonnet"]}}}, roster())
        self.assertEqual(probs, ["t: candidate claude-fable-5-2 is not in the roster"])


# ---------- R6 and R7: docs follow the code ----------

R6_FILES = ("README.md", "skills/frontier-orchestration/SKILL.md", "skills/frontier-orchestration/references/pipeline.md",
            "skills/frontier-orchestration/references/providers.md", "docs/providers.md", "docs/how-it-works.md",
            "docs/cost.md", "llms.txt", "commands/setup.md")


class R6R7Docs(unittest.TestCase):
    def flat(self, rel):
        return " ".join(read_text(os.path.join(ROOT, rel)).split())

    def test_every_review_loop_line_carries_round(self):
        for rel in ("README.md", "skills/frontier-orchestration/SKILL.md",
                    "skills/frontier-orchestration/references/pipeline.md"):
            text = read_text(os.path.join(ROOT, rel))
            runs = [m.group(0) for m in re.finditer(r"(?:fo\.py|FO) review --[^\n`]*", text)
                    if "--reviewers" in m.group(0) or "--prompt" in m.group(0)]
            self.assertTrue(runs, rel)
            self.assertNotRegex(text, r"(?m)(?:fo\.py|FO) review\s*$", "a review line wrapped before its flags")
            for line in runs:
                with self.subTest(path=rel, line=line[:60]):
                    self.assertIn("--round", line)

    def test_no_fixed_reviewer_count_in_the_gate(self):
        for rel in R6_FILES:
            text = self.flat(rel).lower()
            for phrase in ("both blind reviewers", "both reviewers approve", "both approve", "two approvals",
                           "until two reviewers", "two blind reviewers approve"):
                with self.subTest(path=rel, phrase=phrase):
                    self.assertNotIn(phrase, text)
        for rel in ("skills/frontier-orchestration/SKILL.md", "skills/frontier-orchestration/references/pipeline.md",
                    "README.md"):
            with self.subTest(path=rel):
                self.assertIn("every reviewer of that round approves the same commit", self.flat(rel))

    def test_no_pre_existing_fix_in_the_loop_wording(self):
        for d, dirs, files in os.walk(ROOT):
            dirs[:] = [x for x in dirs if x not in (".git", "node_modules", ".claude", "__pycache__")
                       and os.path.join(d, x) != os.path.join(ROOT, "npm", "bundle")]  # a build copy (ignored)
            for name in files:
                if not name.endswith((".md", ".py", ".txt", ".json")) or name == os.path.basename(__file__):
                    continue
                rel = os.path.relpath(os.path.join(d, name), ROOT)
                text = " ".join(read_text(os.path.join(d, name)).split()).lower()
                with self.subTest(path=rel):
                    self.assertNotIn("fixed in the loop only at blocker or high", text)
                    self.assertNotIn("pre-existing finding is fixed in the loop", text)

    def test_max_rounds_one_never_fixes_a_deferred_item(self):
        gate = self.flat("skills/frontier-orchestration/SKILL.md").lower()
        start = gate.index("**code ship-gate loop:**")
        gate = gate[start:gate.index("-> retro", start)]
        self.assertNotIn("its blocker and high findings are fixed", gate)
        self.assertIn("fix only the `fix now` list", gate)
        self.assertIn("never fix an item that triage deferred", gate)

    def test_docs_say_triage_cannot_read_prose(self):
        for rel in ("skills/frontier-orchestration/references/pipeline.md", "docs/how-it-works.md"):
            with self.subTest(path=rel):
                self.assertIn("a defect written only in prose is outside what triage can see", self.flat(rel))

    def test_docs_say_config_get_prints_the_file(self):
        for rel in ("docs/install.md", "skills/frontier-orchestration/references/pipeline.md"):
            with self.subTest(path=rel):
                self.assertIn("`fo.py config get` and `fo.py config show` print the config file", self.flat(rel))
        with Isolated() as iso:
            p = run_fo(iso.home, "policy", env_extra={"FO_PROFILE": "cheap"})
            self.assertIn("  FO_PROFILE applies on top of the config file; fo.py config get and show print the "
                          "file only", p.stdout.splitlines())
            self.assertEqual(run_fo(iso.home, "config", "get", "policy.profile",
                                    env_extra={"FO_PROFILE": "cheap"}).stdout.strip(), '"frontier"')


if __name__ == "__main__":
    unittest.main()
