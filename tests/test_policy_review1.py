"""Cross-vendor review round 1 of the policy change: one test per finding that held.

The triage parser, the title merge, the one-read policy, the flag values, the over-cap reason, the
tier lookup, the ESCALATE rule, the order of the cap check, `config set SECTION null`, the effort
notice and the docs. Vendor CLIs are fake shell scripts; no test calls a real vendor.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import unittest

from helpers import ROOT, SKILL, Isolated, Server, read_json, read_text, run_fo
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
    """Round 1 cases, now under ruling R1' (round 3): only exact lines are parsed; a line with
    upper case FINDING or VERDICT that is not exact is label-like (one unlabelled item per file,
    verdict request_changes); other prose is never parsed; a request_changes answer always gives
    one fix-now item (the backstop). An approve answer with prose only gives nothing (outside what
    triage can see; the driver reads it)."""

    def test_inline_lowercase_finding_is_prose_and_the_backstop_holds(self):
        d = triage(answer("FINDING | low | introduced | a.py:1 | nit",
                          "Also: finding | blocker | introduced | b.py:2 | lost writes", "VERDICT | request_changes"))
        self.assertEqual([i["reason"] for i in d["fix_now"]], [fo_policy.BACKSTOP])
        self.assertEqual([i["line"] for i in d["deferred"]], ["1"])

    def test_severity_label_without_finding_word_is_prose_and_the_backstop_holds(self):
        for line in ("BLOCKER: b.py:2 loses writes", "**High**: the cache key misses the user", "[critical] | x"):
            with self.subTest(line=line):
                d = triage(answer("FINDING | low | introduced | a.py:1 | nit", line, "VERDICT | request_changes"))
                self.assertEqual([i["reason"] for i in d["fix_now"]], [fo_policy.BACKSTOP])
        d = triage(answer("High-level summary follows.", "VERDICT | approve"))
        self.assertEqual(d["fix_now"], [])

    def test_second_finding_on_one_line_is_unlabelled(self):
        d = triage(answer("FINDING | low | introduced | a.py:1 | nit FINDING | blocker | introduced | b.py:2 | data loss",
                          "VERDICT | request_changes"))
        self.assertEqual([i["reason"] for i in d["fix_now"]], [fo_policy.LABEL_LIKE.format(n=1)])
        self.assertEqual(d["deferred"], [])

    def test_prefixed_verdict_is_label_like(self):
        for line in ("Final: VERDICT | request_changes", "- **VERDICT** | request_changes", "Final: VERDICT | approve"):
            with self.subTest(line=line):
                d = triage(answer("FINDING | low | introduced | a.py:1 | nit", "VERDICT | approve", line))
                self.assertEqual(d["files"][0]["verdict"], "request_changes")
                self.assertEqual([i["reason"] for i in d["fix_now"]], [fo_policy.LABEL_LIKE.format(n=1)])

    def test_prose_with_a_label_word_is_prose(self):
        d = triage(answer("No further findings.", "VERDICT | approve"))
        self.assertEqual(d["fix_now"], [])

    def test_table_and_bold_labels_fail_closed(self):
        d = triage(answer("| FINDING | blocker | introduced | src/a.py:1 | t |", "**VERDICT** | approve"))
        self.assertEqual((d["unlabelled"], [i["reason"] for i in d["fix_now"]], d["files"][0]["verdict"]),
                         (1, [fo_policy.LABEL_LIKE.format(n=2)], "request_changes"))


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
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--round=7")  # ruling R2: read as --round 7
            self.assertEqual(p.returncode, 1)
            self.assertTrue(p.stderr.startswith("STOP: round 7 is above the round cap 6"), p.stderr)
            self.assertFalse(box.ran())

    def test_run_round_over_cap_refuses_flag_as_reason(self):
        with Isolated() as iso:
            run_fo(iso.home, "lessons", "run-new", "--id", RUN, "--project", "demo", "--artefact", "code",
                   "--title", "t")
            p = run_fo(iso.home, "lessons", "run-round", RUN, "--round", "9", "--reviewer", "codex", "--verdict",
                       "approve", "--cause", "fix_regression", "--over-cap=--json")
            self.assertEqual(p.returncode, 1)
            self.assertIn("--over-cap needs a value", p.stderr)

    def test_setup_equals_form_read_and_flag_value_refused(self):
        """Ruling R2: `--max-rounds=1` is read as `--max-rounds 1` (round 1 refused the = form)."""
        base = ("setup", "--non-interactive", "--jev", "off", "--providers", "claude", "--telemetry", "no")
        with Isolated() as iso:
            p = run_fo(iso.home, *base, "--fix-floor", "--max-rounds", "2")
            self.assertEqual((p.returncode, p.stderr.strip()), (1, "--fix-floor needs a value"))
            self.assertFalse(os.path.exists(os.path.join(iso.home, CONFIG)))
            p = run_fo(iso.home, *base, "--max-rounds=1", "--profile=cheap")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(read_json(os.path.join(iso.home, CONFIG))["policy"], {"profile": "cheap", "max_rounds": 1})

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
            self.assertEqual(self.notes_of(iso.home)[-1], "[fo:over-cap] owner approved; updated note")

    def test_reason_survives_cheap_to_frontier(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 4):
                self.round(iso.home, n, env={"FO_PROFILE": "cheap"})
            self.round(iso.home, 4, "--over-cap", "owner ok", env={"FO_PROFILE": "cheap"})
            self.round(iso.home, 4, "--replace", "--note", "new text")  # frontier: round 4 is under the cap
            self.assertEqual(self.notes_of(iso.home)[-1], "[fo:over-cap] owner ok; new text")

    def test_ordinary_note_cannot_pose_as_a_reason(self):
        """Ruling R4: only the marker counts; `over cap: ...` is ordinary text (round 1 refused it)."""
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 4):
                self.round(iso.home, n)
            p = self.round(iso.home, 4, "--note", "[fo:over-cap] x", ok=False)
            self.assertEqual(p.returncode, 1)
            self.assertIn("--note must not start with '[fo:over-cap]'", p.stderr)
            self.round(iso.home, 4, "--note", "over cap: asking owner tomorrow")
            p = self.round(iso.home, 4, "--replace", "--findings", "1", env={"FO_PROFILE": "cheap"}, ok=False)
            self.assertTrue(p.stderr.startswith("STOP: round 4 is above the round cap 3"), p.stderr)

    def test_replace_blank_note_refused(self):
        """Ruling R2: a blank flag value is refused (round 1 kept `--note " "` as a way to clear)."""
        with Isolated() as iso:
            self.new_run(iso.home)
            self.round(iso.home, 1, "--note", "keep me")
            self.round(iso.home, 1, "--replace", "--findings", "2")
            self.assertEqual(self.notes_of(iso.home)[-1], "keep me")
            p = self.round(iso.home, 1, "--replace", "--note", " ", ok=False)
            self.assertEqual((p.returncode, p.stderr.strip()), (1, "--note needs a value"))
            self.assertEqual(self.notes_of(iso.home)[-1], "keep me")

    def test_cap_refusal_comes_before_the_ledger(self):
        with Isolated() as iso:
            log = os.path.join(iso.home, "elsewhere", "missing", "log.md")
            p = run_dbg(iso.home, "lessons", "run-round", RUN, "--round", "7", "--reviewer", "codex", "--verdict",
                        "approve", "--cause", "fix_regression", env={"FO_LEDGER_LOG": log})
            self.assertEqual(p.returncode, 1)
            # Gate A: the cap counts the fix rounds of the run note, so a missing note is refused first.
            self.assertTrue(p.stderr.startswith(f"run note fo-run-{RUN}.md does not exist"), p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertFalse(os.path.exists(os.path.join(iso.home, ".local", "share", "frontier-orchestration")))


# ---------- route: tier lookup and ESCALATE ----------

class RouteRules(unittest.TestCase):
    def test_cap_reads_the_base_name_and_unknown_fails_closed(self):
        r = roster()
        # Ruling R5'': the tier is that of the entry the base name rule (roster id or alias) finds.
        # An exact id is not a roster name at the base, so its tier is unknown: above every cap.
        # A roster id matches by exact case, an alias in any case (base Roster.canonical).
        self.assertEqual((r.cap_tier("fable"), r.cap_tier("opus"), r.cap_tier("OPUS"), r.cap_tier("TERRA"),
                          r.cap_tier("claude-fable-5-2"), r.cap_tier("gpt-9-new")),
                         ("top", "frontier", "unknown", "mid", "unknown", "unknown"))
        for cands, want in ((["claude-fable-5-2", "sonnet"], "sonnet"), (["gpt-9-new", "sonnet"], "sonnet")):
            with self.subTest(cands=cands):
                spec = {"tasks": {"t": {"candidates": cands, "verifiable_by_code": "FULLY"}}}
                d = fo_route.route(spec, r, {"backend": "off"}, policy=pol("cheap"))["t"]
                self.assertEqual(d["model"], want)
        spec = {"tasks": {"t": {"candidates": ["gpt-9-new"], "verifiable_by_code": "FULLY"}}}
        d = fo_route.route(spec, r, {"backend": "off"}, policy=pol("cheap"))["t"]
        self.assertEqual(d["model"], "gpt-9-new")  # the guard: never zero candidates
        self.assertIn("left no candidate", d["why"])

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
        # One request: the choice over every candidate is a near-tie; the capped choice (opus only) is sure.
        confidences = iter([0.5, 0.99])

        def reply(path, body, headers):
            answers = {}
            for qid, q in body["questions"].items():
                answers[qid] = ({"noul": 0.7} if q["type"] == "noul"
                                else {"choice": next(iter(q["criteria"])), "confidence": next(confidences)})
            return 200, {"model": body.get("model"), "answers": answers}

        with Isolated(), Server(reply) as srv:
            d = fo_route.route(spec, roster(), jev_settings(srv.url), policy=pol("cheap"))["t"]
            self.assertEqual(len(srv.requests), 1)
        self.assertEqual((d["model"], d["decision"]), ("opus", "ESCALATE"))
        self.assertIn("without the tier cap: ESCALATE", d["why"])

    def test_one_request_when_the_cap_removes_no_candidate(self):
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
        # Gate A: with --run the last round is the one where the fix-round count reaches the cap
        # minus 1; review prints K, triage gets K, run-round gets the ledger round N.
        self.assertIn("the last round is still reviewed and triaged: the round where the fix-round count reaches "
                      "the cap minus 1 (k equals the cap; without --run, n equals the cap)", gate)
        self.assertIn("fo.py review --run run --round n", gate)
        self.assertIn("k is the fix-round count plus 1", gate)
        self.assertIn("fo.py triage --round k", gate)
        self.assertIn("fo.py lessons run-round run --round n", gate)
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
        # Rulings R1' (round 3) and R4 (round 2) changed these two rules; the docs follow them.
        self.assertIn("`fo.py triage` reads exact lines only", flat(SKILL, "references", "pipeline.md"))
        self.assertIn("a `--note` must not start with `[fo:over-cap]`", flat(SKILL, "references", "ledger.md"))


if __name__ == "__main__":
    unittest.main()
