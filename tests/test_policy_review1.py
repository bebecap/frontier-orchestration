"""Cross-vendor review round 1 of the policy change: one test per finding that held.

The triage parser, the title merge, the one-read policy, the flag values, the over-cap reason, the
tier lookup, the ESCALATE rule, the order of the cap check, `config set SECTION null`, the effort
notice and the docs. Vendor CLIs are fake shell scripts; no test calls a real vendor.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import random
import re
import stat
import unittest

from helpers import ROOT, SKILL, Isolated, Server, read_text, run_fo
from test_policy import (RUN, CONFIG, LedgerBase, ReviewBox, answer, events, jev_settings, judge, pol, roster,
                         run_dbg, write_config)

import fo_config
import fo_policy
import fo_review
import fo_route

# The collector tree at the base commit of this change (5eb77c4): sha256 over the sorted relative
# paths and the sha256 of each file. node_modules, .vercel and .env* (collector/.gitignore) are left out.
COLLECTOR_TREE_SHA256 = "d73d26f53401d79214a415afe8c21059c0ecba31f67e7bfec444eb3d0f0c454b"


def tree_digest(root: str) -> str:
    h = hashlib.sha256()
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in ("node_modules", ".vercel"))
        for f in sorted(files):
            if f.startswith(".env"):
                continue
            p = os.path.join(d, f)
            h.update(os.path.relpath(p, root).replace(os.sep, "/").encode() + b"\0")
            with open(p, "rb") as fh:
                h.update(hashlib.sha256(fh.read()).digest())
    return h.hexdigest()


def triage(text: str, profile: str = "frontier", round_n=None) -> dict:
    return fo_policy.triage([{"file": "a.md", "reviewer": "a", "read": True, "text": text, "reason": None}],
                            pol(profile), round_n)


# ---------- triage: the structural rule ----------

class TriageRule(unittest.TestCase):
    def test_inline_lowercase_finding_is_unlabelled(self):
        d = triage(answer("FINDING | low | introduced | a.py:1 | nit",
                          "Also: finding | blocker | introduced | b.py:2 | lost writes", "VERDICT | request_changes"))
        self.assertEqual([i["reason"] for i in d["fix_now"]], ["FINDING line does not parse: form"])
        self.assertEqual([i["line"] for i in d["deferred"]], [1])

    def test_severity_label_without_finding_word_is_unlabelled(self):
        for line in ("BLOCKER: b.py:2 loses writes", "**High**: the cache key misses the user", "[critical] | x"):
            with self.subTest(line=line):
                d = triage(answer("FINDING | low | introduced | a.py:1 | nit", line, "VERDICT | request_changes"))
                self.assertEqual([i["reason"] for i in d["fix_now"]], ["a severity outside a FINDING line"])
        d = triage(answer("High-level summary follows.", "VERDICT | approve"))
        self.assertEqual(d["fix_now"], [])

    def test_second_finding_on_one_line_is_unlabelled(self):
        d = triage(answer("FINDING | low | introduced | a.py:1 | nit FINDING | blocker | introduced | b.py:2 | data loss",
                          "VERDICT | request_changes"))
        self.assertEqual([i["reason"] for i in d["fix_now"]], ["more than one FINDING or VERDICT on one line"])
        self.assertEqual(d["deferred"], [])

    def test_prefixed_verdict_request_changes_wins(self):
        d = triage(answer("FINDING | low | introduced | a.py:1 | nit", "VERDICT | approve",
                          "Final: VERDICT | request_changes"))
        self.assertEqual(d["files"][0]["verdict"], "request_changes")
        self.assertEqual([i["reason"] for i in d["fix_now"]], ["VERDICT line does not parse"])

    def test_prose_with_a_label_word_is_unlabelled(self):
        d = triage(answer("No further findings.", "VERDICT | approve"))
        self.assertEqual([i["reason"] for i in d["fix_now"]], ["FINDING line does not parse: form"])

    def test_blocker_token_never_ends_with_empty_fix_now(self):
        """Property: decorated and malformed forms of a blocker FINDING line, or of a request_changes
        VERDICT line, never leave `fix now` empty, under every profile and on every round."""
        leads = ["", "- ", "* ", "> ", "1. ", "### ", "| ", "**", "__", "`", "Also: ", "Final: ", "- [ ] ", "  "]
        words = ["FINDING", "finding", "Finding", "FiNdInG", "FINDINGS", "**FINDING**", "_FINDING_"]
        seps = [" | ", "|", " : ", " ; ", " / ", "\t|\t"]
        tails = ["", " |", "**", "`", " FINDING | low | introduced | x.py:1 | y", " VERDICT | approve"]
        rng = random.Random(20261129)
        cases = []  # (the line, it is a verdict line)
        for lead, word, sep, tail in itertools.product(leads, words, seps, tails):
            cases.append((f"{lead}{word}{sep}blocker{sep}introduced{sep}b.py:2{sep}lost writes{tail}", False))
        for lead, word, sep in itertools.product(leads, ["VERDICT", "verdict", "**VERDICT**", "Verdict"], seps):
            cases.append((f"{lead}{word}{sep}request_changes", True))
            cases.append((f"{lead}{word}{sep}Request Changes", True))
        cases.append(("BLOCKER: b.py:2 lost writes", False))
        self.assertGreater(len(cases), 4000)
        for case, is_verdict in cases:
            # A request_changes answer with only a deferred low finding is the fix floor at work, so
            # a verdict line goes with no finding line: the answer then names no finding at all.
            first = "" if is_verdict else rng.choice(["", "FINDING | low | introduced | a.py:1 | nit"])
            text = answer(first, case, rng.choice(["VERDICT | approve", "VERDICT | request_changes", ""]))
            for profile in fo_policy.PROFILES_ORDER:
                d = triage(text, profile, rng.choice([None, 1, 3, 6, 9]))
                if not d["fix_now"]:
                    self.fail(f"fix now is empty for {case!r} ({profile})")
                if is_verdict:
                    self.assertEqual(d["files"][0]["verdict"], "request_changes", case)

    def test_clean_label_lines_still_parse(self):
        d = triage(answer("| FINDING | blocker | introduced | src/a.py:1 | t |", "**VERDICT** | approve"))
        self.assertEqual((d["unlabelled"], [i["line"] for i in d["fix_now"]], d["files"][0]["verdict"]),
                         (0, [1], "approve"))


class TriageMerge(unittest.TestCase):
    def test_same_location_keeps_every_title(self):
        d = triage(answer("FINDING | blocker | introduced | app.py:4 | missing authorization",
                          "FINDING | blocker | introduced | app.py:4 | saves to the wrong account",
                          "FINDING | low | introduced | app.py:4 | missing authorization",
                          "VERDICT | request_changes"))
        self.assertEqual(len(d["fix_now"]), 1)
        self.assertEqual(d["fix_now"][0]["titles"], ["missing authorization", "saves to the wrong account"])
        self.assertIn("       also: saves to the wrong account", fo_policy.render_triage(d).splitlines())


# ---------- policy: one read of the config ----------

class OneRead(unittest.TestCase):
    def test_review_takes_profile_and_cap_from_one_read(self):
        snaps = [{"version": 1, "policy": {"profile": "cheap"}},
                 {"version": 1, "policy": {"profile": "frontier", "max_rounds": 3}}]
        calls = []
        real = fo_config.read_file

        def changing_file(path=None):  # the file changes between two reads
            calls.append(path)
            return json.loads(json.dumps(snaps[min(len(calls) - 1, 1)]))

        with Isolated():
            fo_config.read_file = changing_file
            try:
                with self.assertRaises(fo_review.Stop) as cm:
                    fo_review.check(fo_review.parse_args(["--reviewers", "codex", "--prompt", "x", "--round", "4"]))
            finally:
                fo_config.read_file = real
        self.assertEqual(len(calls), 1)
        self.assertIn("round cap 3 (profile cheap)", str(cm.exception))

    def test_no_resolve_call_reads_the_file_again(self):
        for name in ("fo.py", "fo_review.py", "fo_install.py"):
            src = read_text(os.path.join(SKILL, "scripts", name))
            self.assertNotRegex(src, r"fo_policy\.resolve\([^)]*read_file", name)

    def test_bad_fo_profile_loses_to_a_valid_flag(self):
        with Isolated() as iso:
            p = run_fo(iso.home, "policy", "--profile", "cheap", env_extra={"FO_PROFILE": "typo"})
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(p.stdout.startswith("policy: profile cheap (from flag)"))
            p = run_fo(iso.home, "route", "--demo", "--profile", "fast", env_extra={"FO_PROFILE": "typo",
                                                                                   "FO_JEV_BACKEND": "off"})
            self.assertEqual(p.returncode, 0, p.stderr)
            p = run_dbg(iso.home, "route", "--demo", env={"FO_PROFILE": "typo"})
            self.assertEqual((p.returncode, events(p.stderr)), (1, []))
            self.assertIn("config error: FO_PROFILE must be cheap, fast or frontier", p.stderr)


# ---------- flag values ----------

class FlagValues(unittest.TestCase):
    def test_review_policy_flag_refuses_next_flag_as_value(self):
        with ReviewBox() as box:
            for argv in (("--round", "7", "--over-cap", "--json"), ("--round", "--json"), ("--profile", "--json"),
                         ("--round", "7", "--over-cap", "")):
                with self.subTest(argv=argv):
                    p = box.run("--reviewers", "codex:m1", "--prompt", "x", *argv)
                    self.assertEqual(p.returncode, 1)
                    self.assertRegex(p.stderr.strip(), r"^review refused: --[a-z-]+ needs a value$")
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--round=7")
            self.assertEqual(p.returncode, 1)
            self.assertIn("review refused: unknown argument", p.stderr)
            self.assertFalse(box.ran())

    def test_run_round_over_cap_refuses_flag_as_reason(self):
        with Isolated() as iso:
            run_fo(iso.home, "lessons", "run-new", "--id", RUN, "--project", "demo", "--artefact", "code",
                   "--title", "t")
            p = run_fo(iso.home, "lessons", "run-round", RUN, "--round", "9", "--reviewer", "codex", "--verdict",
                       "approve", "--cause", "fix_regression", "--over-cap=--json")
            self.assertEqual(p.returncode, 1)
            self.assertIn("--over-cap needs a reason", p.stderr)

    def test_setup_equals_form_and_flag_value_refused(self):
        base = ("setup", "--non-interactive", "--jev", "off", "--providers", "claude", "--telemetry", "no")
        with Isolated() as iso:
            for argv, msg in ((("--max-rounds=1",), "--max-rounds=VALUE is not read; give --max-rounds VALUE"),
                              (("--profile=cheap",), "--profile=VALUE is not read; give --profile VALUE"),
                              (("--fix-floor", "--max-rounds", "2"), "--fix-floor needs a value")):
                with self.subTest(argv=argv):
                    p = run_fo(iso.home, *base, *argv)
                    self.assertEqual(p.returncode, 1, p.stdout)
                    self.assertEqual(p.stderr.strip(), msg)
                    self.assertFalse(os.path.exists(os.path.join(iso.home, CONFIG)))

    def test_route_policy_triage_refuse_flag_as_value(self):
        with Isolated() as iso:
            p = run_fo(iso.home, "route", "--demo", "--profile", "--json", env_extra={"FO_JEV_BACKEND": "off"})
            self.assertEqual((p.returncode, p.stderr.strip()), (1, "route failed: --profile needs a value"))
            p = run_fo(iso.home, "policy", "--profile", "--json")
            self.assertEqual((p.returncode, p.stderr.strip()), (1, "policy refused: --profile needs a value"))
            p = run_fo(iso.home, "triage", "a.md", "--round", "--json")
            self.assertEqual((p.returncode, p.stderr.strip()), (1, "triage refused: --round needs a value"))


# ---------- run-round: the over-cap reason ----------

class OverCapReason(LedgerBase):
    def test_reason_survives_a_raised_cap_and_a_new_note(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 7):
                self.round(iso.home, n)
            self.round(iso.home, 7, "--over-cap", "owner approved")
            self.assertEqual(run_fo(iso.home, "config", "set", "policy.max_rounds", "8").returncode, 0)
            self.round(iso.home, 7, "--replace", "--note", "updated note")
            self.assertEqual(self.notes_of(iso.home)[-1], "over cap: owner approved; updated note")

    def test_reason_survives_cheap_to_frontier(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 4):
                self.round(iso.home, n, env={"FO_PROFILE": "cheap"})
            self.round(iso.home, 4, "--over-cap", "owner ok", env={"FO_PROFILE": "cheap"})
            self.round(iso.home, 4, "--replace", "--note", "new text")  # frontier: round 4 is under the cap
            self.assertEqual(self.notes_of(iso.home)[-1], "over cap: owner ok; new text")

    def test_ordinary_note_cannot_pose_as_a_reason(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 4):
                self.round(iso.home, n)
            for text in ("over cap: asking owner tomorrow", "Over Cap: x", "over cap:x"):
                with self.subTest(note=text):
                    p = self.round(iso.home, 4, "--note", text, ok=False)
                    self.assertEqual(p.returncode, 1)
                    self.assertIn("--note must not start with 'over cap:'", p.stderr)
            self.round(iso.home, 4, "--note", "over capacity is fine")
            p = self.round(iso.home, 4, "--replace", "--findings", "1", env={"FO_PROFILE": "cheap"}, ok=False)
            self.assertTrue(p.stderr.startswith("STOP: round 4 is above the round cap 3"), p.stderr)

    def test_replace_blank_note_clears_as_before(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.round(iso.home, 1, "--note", "keep me")
            self.round(iso.home, 1, "--replace", "--findings", "2")
            self.assertEqual(self.notes_of(iso.home)[-1], "keep me")
            self.round(iso.home, 1, "--replace", "--note", " ")
            self.assertEqual(self.notes_of(iso.home)[-1], "")

    def test_cap_refusal_comes_before_the_ledger(self):
        with Isolated() as iso:
            log = os.path.join(iso.home, "elsewhere", "missing", "log.md")
            p = run_dbg(iso.home, "lessons", "run-round", RUN, "--round", "7", "--reviewer", "codex", "--verdict",
                        "approve", "--cause", "fix_regression", env={"FO_LEDGER_LOG": log})
            self.assertEqual(p.returncode, 1)
            self.assertTrue(p.stderr.startswith("STOP: round 7"), p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertFalse(os.path.exists(os.path.join(iso.home, ".local", "share", "frontier-orchestration")))


# ---------- route: tier lookup and ESCALATE ----------

class RouteRules(unittest.TestCase):
    def test_cap_resolves_exact_ids_and_unknown_fails_closed(self):
        r = roster()
        self.assertEqual((r.cap_tier("claude-fable-5-2"), r.cap_tier("CLAUDE-OPUS-5-5"), r.cap_tier("terra"),
                          r.cap_tier("gpt-9-new")), ("top", "frontier", "mid", "unknown"))
        for cands, want in ((["claude-fable-5-2", "sonnet"], "sonnet"), (["gpt-9-new", "sonnet"], "sonnet")):
            with self.subTest(cands=cands):
                spec = {"tasks": {"t": {"candidates": cands, "verifiable_by_code": "FULLY"}}}
                d = fo_route.route(spec, r, {"backend": "off"}, policy=pol("cheap"))["t"]
                self.assertEqual(d["model"], want)
        spec = {"tasks": {"t": {"candidates": ["gpt-9-new"], "verifiable_by_code": "FULLY"}}}
        d = fo_route.route(spec, r, {"backend": "off"}, policy=pol("cheap"))["t"]
        self.assertEqual(d["model"], "gpt-9-new")  # the guard: never zero candidates
        self.assertIn("left no candidate", d["why"])
        base = {"tasks": {"t": {"candidates": ["claude-fable-5-2", "sonnet"], "verifiable_by_code": "FULLY"}}}
        self.assertEqual(fo_route.route(base, r, {"backend": "off"})["t"]["model"], "claude-fable-5-2")  # no profile: as before

    def test_cap_never_removes_an_escalate_heuristic(self):
        spec = {"tasks": {"t": {"candidates": ["fable", "gemini-4-argon", "opus"], "verifiable_by_code": "no"}}}
        with Isolated() as iso:
            path = os.path.join(iso.home, ".config", "frontier-orchestration", "roster.json")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"models": {"gemini-4-argon": {"tier": "top"}}}, f)
            r = fo_route.Roster(fo_config.roster())
        free = fo_route.route(spec, r, {"backend": "off"})["t"]
        self.assertEqual((free["decision"], free["stakes"]), ("ESCALATE", 0.65))
        for name in fo_policy.PROFILES_ORDER:
            with self.subTest(profile=name):
                d = fo_route.route(spec, r, {"backend": "off"}, policy=pol(name))["t"]
                self.assertEqual(d["decision"], "ESCALATE")
                if name != "frontier":
                    self.assertEqual(d["model"], "opus")
                    self.assertIn("without the tier cap: ESCALATE", d["why"])

    def test_cap_never_removes_an_escalate_jev(self):
        spec = {"tasks": {"t": {"candidates": ["fable", "opus"]}}}
        # Request 1 (every candidate) is a near-tie; request 2 (capped: opus only) is sure.
        confidences = iter([0.5, 0.99])

        def reply(path, body, headers):
            answers = {}
            for qid, q in body["questions"].items():
                answers[qid] = ({"noul": 0.7} if q["type"] == "noul"
                                else {"choice": next(iter(q["criteria"])), "confidence": next(confidences)})
            return 200, {"model": body.get("model"), "answers": answers}

        with Isolated(), Server(reply) as srv:
            d = fo_route.route(spec, roster(), jev_settings(srv.url), policy=pol("cheap"))["t"]
            self.assertEqual(len(srv.requests), 2)
        self.assertEqual((d["model"], d["decision"]), ("opus", "ESCALATE"))
        self.assertIn("without the tier cap: ESCALATE", d["why"])

    def test_second_request_only_when_the_cap_removes_a_candidate(self):
        spec = {"tasks": {"t": {"candidates": ["opus", "gpt-6.1-sol"]}}}
        for stakes in (0.3, 0.7):
            with self.subTest(stakes=stakes), Isolated(), Server(judge({"t": stakes})) as srv:
                fo_route.route(spec, roster(), jev_settings(srv.url), policy=pol("cheap"))
                self.assertEqual(len(srv.requests), 1)


# ---------- config set SECTION null ----------

class ConfigSetNull(unittest.TestCase):
    def test_section_null_refused(self):
        with Isolated() as iso:
            for section in ("policy", "ledger", "telemetry", "refresh"):
                with self.subTest(section=section):
                    p = run_fo(iso.home, "config", "set", section, "null")
                    self.assertEqual(p.returncode, 1)
                    self.assertIn(f"config error: {section} must be a JSON object, not NoneType", p.stderr)
                    self.assertFalse(os.path.exists(os.path.join(iso.home, CONFIG)))
            self.assertEqual(run_fo(iso.home, "config", "set", "policy.profile", "cheap").returncode, 0)


# ---------- review: effort that a CLI cannot take ----------

CLAUDE = '#!/bin/sh\necho "$*" >> "$MARKS/claude_ran"\ncat >/dev/null\necho REVIEW\n'


class EffortNotice(unittest.TestCase):
    def test_review_names_reviewers_that_ignore_effort(self):
        with ReviewBox() as box:
            path = os.path.join(box.bin, "claude")
            with open(path, "w", encoding="utf-8") as f:
                f.write(CLAUDE)
            os.chmod(path, stat.S_IRWXU)
            p = box.run("--reviewers", "codex:m1,claude", "--prompt", "x", "--profile", "fast")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("effort low is not passed to claude (cli): no effort flag exists for that CLI, so it "
                          "uses its own default", p.stderr.splitlines())
            self.assertNotIn("--effort", read_text(os.path.join(box.marks, "claude_ran")))
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--profile", "fast")
            self.assertNotIn("effort", p.stderr)
            p = box.run("--reviewers", "claude", "--prompt", "x")
            self.assertNotIn("effort", p.stderr)  # frontier: no effort, so nothing to say


# ---------- docs and the collector ----------

class DocsAndCollector(unittest.TestCase):
    def test_collector_tree_unchanged(self):
        self.assertEqual(tree_digest(os.path.join(ROOT, "collector")), COLLECTOR_TREE_SHA256)

    def test_skill_gate_triages_the_last_round(self):
        text = read_text(os.path.join(SKILL, "SKILL.md"))
        gate = text[text.index("**Code ship-gate loop:**"):]
        gate = " ".join(gate[:gate.index("RETRO\n```")].split()).lower()
        self.assertIn("the last round (n equals the cap) is still reviewed and triaged", gate)
        self.assertLess(gate.index("fo.py triage"), gate.index("above the cap: stop"))

    def test_install_guide_lists_the_profile_question(self):
        text = read_text(os.path.join(ROOT, "docs", "install.md"))
        self.assertIn("The installer asks five questions.", text)
        self.assertRegex(text, r"\n4\. \*\*Review profile\.\*\*")

    def test_pipeline_launches_the_reviewers_count(self):
        text = " ".join(read_text(os.path.join(SKILL, "references", "pipeline.md")).split())
        self.assertIn("the `reviewers` field of the decision", text)

    def test_docs_name_the_effort_and_label_rules(self):
        def flat(*rel):
            return " ".join(read_text(os.path.join(*rel)).split())
        self.assertIn("have no effort flag", flat(SKILL, "references", "providers.md"))
        self.assertIn("effort is not passed", flat(ROOT, "docs", "providers.md"))
        self.assertIn("has the word FINDING or VERDICT", flat(SKILL, "references", "pipeline.md"))
        self.assertIn("a `--note` must not start with `over cap:`", flat(SKILL, "references", "ledger.md"))


if __name__ == "__main__":
    unittest.main()
