"""Cross-vendor review round 5 of the policy change (rulings F1 to F7).

F1: after the one reply, a pick outside the candidates is a final REJECT, as at the base; any
other task needs every capped answer that the request asked for it.
F2: a roster tier that is not a string is unknown tier. F3: the tier cap reads each rank once.
F4: route refuses a bad argument before it loads the roster. F5: a stored policy value of a wrong
JSON type is a config error, never a traceback. F6 and F7: texts and docs.
No test calls a real vendor or a real judge: the judge is scripted (fo_jev.ask is replaced).
"""

from __future__ import annotations

import copy
import itertools
import json
import os
import re
import stat
import subprocess
import sys
import unittest

from helpers import FO, ROOT, SKILL, Isolated, clean_env, read_json, read_text, run_fo
from test_policy import CONFIG, RUN, LedgerBase, ReviewBox, pol, write_config
from test_policy_review4 import BASE, base_keys, run_route, shipped

import fo_policy
import fo_route

ROUTE_KEYS = ("route_t", "stakes_t")


def answer_with(stakes: float, free: str, omit=()):
    """A judge answer: stakes, the uncapped pick `free`, and each capped choice picks the first
    candidate of its own set. Every question key in `omit` is left out."""
    def answer(qid, q):
        if qid in omit:
            return None
        if q["type"] == "noul":
            return {"noul": stakes}
        if qid.startswith("route_"):
            return {"choice": free, "confidence": 0.95}
        return {"choice": next(iter(q["criteria"])), "confidence": 0.95}
    return answer


def asked(roster, spec, profile) -> list:
    """The question keys of the one request of a route."""
    _, judge = run_route(fo_route, spec, roster, answer_with(0.3, "sonnet"), pol(profile))
    return sorted(judge.requests[0]["questions"])


# ---------- F1: one-request answers ----------

class F1CappedAnswers(unittest.TestCase):
    # Under cheap and fast: 0, 1 and 2 capped questions for one task.
    CANDS = {0: ["sonnet", "haiku"], 1: ["fable", "sonnet"], 2: ["fable", "opus", "sonnet"]}

    def setUp(self):
        self.roster = fo_route.Roster(shipped())

    def test_the_reviewer_inputs(self):
        # Sol: the uncapped pick haiku is no candidate; the capped answer is left out: REJECT, exit 2, as at base.
        spec = {"tasks": {"t": {"what": "x", "candidates": ["fable", "sonnet"]}}}
        answer = answer_with(0.20, "haiku", omit=("capped_low_t", "capped_high_t"))
        want, _ = run_route(BASE, spec, BASE.Roster(shipped()), answer)
        self.assertEqual((want[1]["t"]["decision"], want[1]["t"]["model"]), ("REJECT", "haiku"))
        for profile in ("cheap", "fast"):
            with self.subTest(profile=profile):
                got, judge = run_route(fo_route, spec, self.roster, answer, pol(profile))
                self.assertIn("capped_low_t", judge.requests[0]["questions"])  # the capped question was asked
                self.assertEqual(base_keys(got, want), want)
        # Astra: three candidates, stakes 0.20: leaving out either capped answer fails the route.
        spec = {"tasks": {"t": {"what": "x", "candidates": ["fable", "opus", "sonnet"]}}}
        for omit in ("capped_high_t", "capped_low_t"):
            with self.subTest(omit=omit):
                got, _ = run_route(fo_route, spec, self.roster, answer_with(0.20, "fable", (omit,)), pol("cheap"))
                self.assertEqual(got, ("RouteError", "invalid judge reply: missing or malformed answers for task t"))

    def test_every_answer_missing_in_turn_for_one_task(self):
        seen = set()
        for n, cands in self.CANDS.items():
            spec = {"tasks": {"t": {"what": "x", "candidates": cands}}}
            for profile in ("cheap", "fast"):
                keys = asked(self.roster, spec, profile)
                capped = [k for k in keys if k not in ROUTE_KEYS]
                self.assertEqual(len(capped), n, keys)
                omits = [()] + [(k,) for k in keys] + ([tuple(capped)] if len(capped) > 1 else [])
                for stakes, free, omit in itertools.product((0.2, 0.7), (cands[0], "gpt-6.1-sol"), omits):
                    with self.subTest(capped=n, profile=profile, stakes=stakes, free=free, omit=omit):
                        answer = answer_with(stakes, free, omit)
                        got, judge = run_route(fo_route, spec, self.roster, answer, pol(profile))
                        self.assertEqual(len(judge.requests), 1)
                        want, _ = run_route(BASE, spec, BASE.Roster(shipped()), answer)
                        if set(omit) & set(ROUTE_KEYS):  # a base answer is missing: as at base
                            self.assertEqual(got, want)
                            self.assertEqual(got[0], "RouteError")
                        elif free not in cands:  # REJECT is final; no capped answer is needed
                            self.assertEqual(base_keys(got, want), want)
                            self.assertEqual(got[1]["t"]["decision"], "REJECT")
                        elif omit:  # a capped answer of a task that is not a REJECT is missing
                            self.assertEqual(got, ("RouteError",
                                                   "invalid judge reply: missing or malformed answers for task t"))
                        else:
                            self.assertEqual(got[0], "ok")
                        seen.add(got[0] if got[0] != "ok" else got[1]["t"]["decision"])
        self.assertTrue({"RouteError", "REJECT", "act"} <= seen, seen)  # not vacuous

    def test_three_tasks_in_every_order(self):
        tasks = {f"t{n}": {"what": "x", "candidates": c} for n, c in self.CANDS.items()}
        for profile in ("cheap", "fast"):
            spec = {"tasks": tasks}
            _, judge = run_route(fo_route, spec, self.roster, answer_with(0.3, "sonnet"), pol(profile))
            keys = sorted(judge.requests[0]["questions"])
            self.assertEqual(len([k for k in keys if k.startswith("capped_")]), 3, keys)
            for rejected, omit in itertools.product(([], ["t1"], ["t2"], ["t1", "t2"]), [()] + [(k,) for k in keys]):
                def answer(qid, q):
                    if qid in omit:
                        return None
                    if q["type"] == "noul":
                        return {"noul": 0.2}
                    tid = qid.rsplit("_", 1)[1]
                    free = "gpt-6.1-sol" if tid in rejected else next(iter(q["criteria"]))
                    return {"choice": free if qid.startswith("route_") else next(iter(q["criteria"])),
                            "confidence": 0.95}
                results = []
                for order in itertools.permutations(tasks):
                    got, _ = run_route(fo_route, {"tasks": {t: tasks[t] for t in order}}, self.roster, answer,
                                       pol(profile))
                    results.append(got if got[0] != "ok" else ("ok", {t: got[1][t] for t in sorted(got[1])}))
                with self.subTest(profile=profile, rejected=rejected, omit=omit):
                    self.assertEqual([r for r in results if r != results[0]], [])
                    gone = omit[0] if omit else None
                    owner = gone.rsplit("_", 1)[1] if gone else None
                    if gone is None or (gone.startswith("capped_") and owner in rejected):
                        self.assertEqual(results[0][0], "ok")
                        self.assertEqual(sorted(t for t, d in results[0][1].items() if d["decision"] == "REJECT"),
                                         sorted(rejected))
                    else:
                        self.assertEqual(results[0][0], "RouteError")


# ---------- F2: a roster tier of a wrong type ----------

class F2TierOfAWrongType(unittest.TestCase):
    def test_a_tier_that_is_not_a_string_is_unknown(self):
        spec = {"tasks": {"t": {"what": "x", "candidates": ["opus", "haiku"]}}}
        for tier in (["frontier"], {"frontier": 1}, 3, 2.5, True, None, "gold"):
            data = shipped()
            data["models"]["opus"]["tier"] = tier
            r = fo_route.Roster(copy.deepcopy(data))
            with self.subTest(tier=tier):
                self.assertEqual(r.cap_tier("opus"), "unknown")
                self.assertEqual(r.cap_rank("opus"), fo_route.UNKNOWN_RANK)
                for profile in ("cheap", "fast"):
                    got, _ = run_route(fo_route, spec, r, answer_with(0.7, "haiku"), pol(profile))
                    self.assertEqual((got[0], got[1]["t"]["decision"], got[1]["t"]["model"]), ("ok", "act", "haiku"))
        self.assertEqual(fo_route.Roster(shipped()).cap_tier("opus"), "frontier")


# ---------- F3: the zero-candidate guard is linear ----------

class F3GuardCost(unittest.TestCase):
    N = 1500

    def test_cap_candidates_reads_each_rank_once(self):
        r = fo_route.Roster(shipped())
        for cands in (["fable"] * self.N, [f"mystery-{i}" for i in range(self.N)]):
            calls = []

            def rank(c):
                calls.append(c)
                return r.cap_rank(c)
            kept, removed, guard = fo_policy.cap_candidates(cands, rank, fo_route.TIER_RANK["mid"])
            self.assertEqual((len(kept), removed, guard), (self.N, [], True))
            self.assertEqual(len(calls), self.N)

    def test_a_route_reads_each_rank_once_per_task(self):
        r = fo_route.Roster(shipped())
        calls = []
        real = r.cap_rank
        r.cap_rank = lambda c: calls.append(c) or real(c)
        spec = {"tasks": {"t": {"what": "x", "candidates": ["fable"] * self.N + ["opus", "sonnet"]},
                          "u": {"what": "x", "candidates": ["fable"] * self.N}}}
        for profile in ("cheap", "fast"):
            for stakes in (0.2, 0.7):
                del calls[:]
                with self.subTest(profile=profile, stakes=stakes):
                    got, _ = run_route(fo_route, spec, r, answer_with(stakes, "fable"), pol(profile))
                    self.assertEqual(got[0], "ok")
                    self.assertEqual(len(calls), 2 * self.N + 2)
        del calls[:]
        fo_route.route(spec, r, {"backend": "off"}, policy=pol("cheap"))
        self.assertEqual(len(calls), 2 * self.N + 2)


# ---------- F4: route refuses a bad argument before the roster ----------

BAD_ROUTE_ARGS = [("--profile", "fast", "--profile", "cheap"), ("--profile=fast", "--profile", "cheap"),
                  ("--profile",), ("--profile", ""), ("--profile", "  "), ("--profile=",), ("--profile", "--json"),
                  ("--profile", " --json"), ("--",), ("--profile", "gold"), ("--profile=gold",),
                  ("--json=yes",)]


class F4ArgumentsBeforeTheRoster(unittest.TestCase):
    def test_a_bad_argument_is_refused_before_a_bad_roster(self):
        with Isolated() as iso:
            path = os.path.join(iso.home, ".config", "frontier-orchestration", "roster.json")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write("{not json")
            env = {"FO_JEV_BACKEND": "off"}
            for argv in BAD_ROUTE_ARGS:
                for where in ("front", "back"):
                    args = ("--demo",) + argv if where == "back" else argv + ("--demo",)
                    with self.subTest(args=args):
                        p = run_fo(iso.home, "route", *args, env_extra=env)
                        self.assertEqual((p.returncode, p.stdout), (1, ""), p.stderr)
                        self.assertTrue(p.stderr.startswith("route failed: "), p.stderr)
                        self.assertNotIn("roster.json", p.stderr)
            p = run_fo(iso.home, "route", "--demo", env_extra={**env, "FO_PROFILE": "typo"})
            self.assertEqual(p.stderr.strip(), "config error: FO_PROFILE must be cheap, fast or frontier, not 'typo'")
            for args in (("--demo", "--profile", "fast"), ("--demo",), ("--check",)):
                with self.subTest(args=args):  # good arguments: the roster is still read, and its error shown
                    p = run_fo(iso.home, "route", *args, env_extra=env)
                    self.assertEqual(p.returncode, 1)
                    self.assertTrue(p.stderr.startswith("config error: cannot read "), p.stderr)
                    self.assertIn("roster.json", p.stderr)


# ---------- F5: stored policy values of a wrong JSON type ----------

JSON_TYPES = [None, True, False, 0, 3, 3.5, -1, "", "x", "cheap", "high", [], ["x"], {}, {"a": 1}]
ITEMS = [None, True, 7, 1.5, "x", [], ["introduced"], {}, {"a": 1}]
GOOD = {"profile": [None, "cheap"], "max_rounds": [None, 3], "fix_floor": [None, "high"], "fix_order": [None]}


def stored_values():
    """(key, value, valid) for every policy key and every JSON type, and fix_order items too."""
    for key in fo_policy.POLICY_KEYS:
        for v in JSON_TYPES:
            yield key, v, any(type(v) is type(g) and v == g for g in GOOD[key])
    for a, b in itertools.product(ITEMS + ["introduced", "pre-existing"], repeat=2):
        yield "fix_order", [a, b], sorted(map(str, [a, b])) == ["introduced", "pre-existing"] and \
            all(isinstance(x, str) for x in (a, b))
    yield "fix_order", ["introduced"], False
    yield "fix_order", ["introduced", "pre-existing", "introduced"], False


class F5StoredTypes(unittest.TestCase):
    def test_every_key_and_type_gives_a_field_error_and_no_exception(self):
        import fo_config
        n = 0
        for key, value, ok in stored_values():
            with self.subTest(key=key, value=value):
                why = fo_policy.section_problem({key: value})
                self.assertEqual(why is None, ok, why)
                if not ok:
                    self.assertTrue(why.startswith(f"policy.{key} "), why)
                    with self.assertRaises(fo_config.ConfigError):
                        fo_config.effective({"policy": {key: value}}, with_env=False)
                else:
                    fo_policy.resolve(fo_config.effective({"policy": {key: value}}, with_env=False), {})
                n += 1
        self.assertGreater(n, 140)

    BAD = [{"profile": []}, {"profile": {}}, {"profile": True}, {"profile": 3}, {"max_rounds": "3"},
           {"fix_floor": []}, {"fix_floor": {}}, {"fix_order": ["introduced", 7]},
           {"fix_order": ["introduced", None]}, {"fix_order": [{}, {}]}, {"fix_order": [[1], [2]]}, {"fix_order": {}}]
    COMMANDS = [("config", "show"), ("config", "get", "policy.profile"), ("policy",), ("policy", "--json"),
                ("route", "--demo"), ("doctor",), ("triage", "a.md"),
                ("setup", "--jev", "off", "--providers", "claude", "--telemetry", "no", "--non-interactive"),
                ("setup", "--max-rounds", "4", "--jev", "off", "--providers", "claude", "--telemetry", "no",
                 "--non-interactive")]

    def test_every_command_gives_the_config_error(self):
        with Isolated() as iso:
            with open(os.path.join(iso.home, "a.md"), "w", encoding="utf-8") as f:
                f.write("VERDICT | approve\n")
            for stored, argv in itertools.product(self.BAD, self.COMMANDS):
                key = next(iter(stored))
                with self.subTest(stored=stored, argv=argv):
                    path = write_config(iso.home, {"policy": stored})
                    before = read_text(path)
                    p = run_fo(iso.home, *argv, env_extra={"FO_JEV_BACKEND": "off"})
                    out = p.stdout + p.stderr
                    if key == "max_rounds" and "--max-rounds" in argv:  # the flag replaces the bad value
                        self.assertEqual(p.returncode, 0, out)
                        continue
                    self.assertEqual(p.returncode, 1, out)
                    self.assertNotIn("Traceback", out)
                    self.assertNotIn("fo.py failed", out)
                    self.assertIn(f"policy.{key} ", out)
                    self.assertTrue(p.stderr.startswith("config error: ") or out.startswith("FAIL config: "), out)
                    self.assertEqual(read_text(path), before)

    def install(self, home, answers):
        env = clean_env(home, PATH=os.path.join(home, "bin") + ":/usr/bin:/bin", FO_TUI="plain")
        return subprocess.run([sys.executable, "-I", FO, "install"], input="\n".join(answers) + "\n",
                              capture_output=True, text=True, env=env, timeout=60, cwd=home)

    def test_the_installer_replaces_a_bad_stored_profile(self):
        with Isolated() as iso:
            b = os.path.join(iso.home, "bin")
            os.makedirs(b)
            path = os.path.join(b, "claude")
            with open(path, "w", encoding="utf-8") as f:
                f.write('#!/bin/sh\ncase "$1" in auth) echo \'{"loggedIn": true}\';; esac\n')
            os.chmod(path, stat.S_IRWXU)
            # engine 4 = none; provider 1 = Claude; telemetry 2 = no; profile 2 = fast; ledger default
            for bad in ("gold", [], {}, 3, True, ["fast"]):
                with self.subTest(stored=bad):
                    write_config(iso.home, {"policy": {"profile": bad, "max_rounds": 4}})
                    p = self.install(iso.home, ["4", "1", "2", "2", ""])
                    self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                    self.assertEqual(read_json(os.path.join(iso.home, CONFIG))["policy"],
                                     {"profile": "fast", "max_rounds": 4})
            for stored in ({"fix_floor": []}, {"fix_order": ["introduced", 7]}, {"max_rounds": "4"}):
                with self.subTest(stored=stored):  # a bad value that the select does not replace
                    path = write_config(iso.home, {"policy": stored})
                    before = read_text(path)
                    p = self.install(iso.home, ["4", "1", "2", "2", ""])
                    out = p.stdout + p.stderr
                    self.assertEqual(p.returncode, 1, out)
                    self.assertIn(f"config error: policy.{next(iter(stored))} ", out)
                    self.assertNotIn("Traceback", out)
                    self.assertEqual(read_text(path), before)


# ---------- F6: texts ----------

class F6Texts(LedgerBase):
    def test_the_last_round_notice_names_the_effective_floor(self):
        for floor in fo_policy.SEVERITIES:
            p = pol("frontier", max_rounds=1, fix_floor=floor)
            text = fo_policy.last_round_text(1, p)
            reopen = [s for s in fo_policy.SEVERITIES
                      if fo_policy.triage([{"file": "a", "reviewer": "a", "read": True, "reason": "",
                                            "text": f"FINDING | {s} | introduced | a.py:1 | x\nVERDICT | approve\n"}],
                                          p, 1)["fix_now"]]
            with self.subTest(floor=floor):
                self.assertIn(f"Only findings at {' or '.join(reopen)} reopen the gate", text)
        self.assertIn("Only findings at blocker reopen the gate", fo_policy.last_round_text(1, pol(fix_floor="blocker")))
        self.assertEqual(fo_policy.last_round_text(6, pol()),
                         "last round: round 6 is the last fix round under the round cap 6 (profile frontier). Only "
                         "findings at blocker or high reopen the gate; list the rest as residue.")  # Gate A wording
        with ReviewBox() as box:
            write_config(box.home, {"policy": {"max_rounds": 1, "fix_floor": "blocker"}})
            p = box.run("--reviewers", "codex:gpt-6.1-sol", "--prompt", "x", "--round", "1")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(p.stderr.splitlines(), [fo_policy.last_round_text(1, pol(max_rounds=1, fix_floor="blocker"))])

    def test_every_refusal_under_the_lock_says_the_round_was_not_recorded(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.round(iso.home, 1, reviewer="claude")
            before = read_text(self.note(iso.home))
            for extra in (("--replace",), ()):
                with self.subTest(extra=extra):
                    reviewer = "codex" if extra else "claude"  # no row to replace; a repeat row
                    p = self.fo(iso.home, "run-round", RUN, "--round", "1", "--reviewer", reviewer, "--verdict",
                                "request_changes", "--cause", "first_review", *extra)
                    self.assertEqual(p.returncode, 1, p.stderr)
                    self.assertIn("The round was not recorded.", p.stderr)
                    self.assertNotIn("Nothing was written", p.stderr)
                    self.assertEqual(read_text(self.note(iso.home)), before)

    def test_the_ledger_guide_says_what_a_refusal_does(self):
        text = " ".join(read_text(os.path.join(SKILL, "references", "ledger.md")).split())
        self.assertNotIn("opens no ledger file", text)
        self.assertIn("A refused replacement records nothing", text)
        self.assertIn("may read the existing run note", text)
        self.assertIn("The round was not recorded.", text)


# ---------- F7: docs ----------

def docs():
    for d, dirs, files in os.walk(ROOT):
        dirs[:] = [x for x in dirs if x not in (".git", "node_modules", ".claude", "tests")
                   and os.path.relpath(os.path.join(d, x), ROOT) != os.path.join("npm", "bundle")]  # a build copy
        for name in files:
            if name.endswith((".md", ".txt")):
                yield os.path.relpath(os.path.join(d, name), ROOT), read_text(os.path.join(d, name))


def flat(rel):
    return " ".join(read_text(os.path.join(ROOT, rel)).split())


class F7Docs(unittest.TestCase):
    def test_the_profile_is_selected_before_the_route(self):
        text = flat("README.md")
        agents = text[text.index("## For agents"):text.index("## Update and uninstall")]
        self.assertLess(agents.index("config set policy.profile P"), agents.index("FO route tasks.json"))
        self.assertLess(agents.index("export FO_PROFILE=P"), agents.index("FO route tasks.json"))
        for rel, start in (("README.md", "## For agents"), ("skills/frontier-orchestration/SKILL.md", "**A profile caps"),
                           ("skills/frontier-orchestration/SKILL.md", "**Code ship-gate loop:**"),
                           ("skills/frontier-orchestration/references/pipeline.md", "## Code ship-gate loop")):
            with self.subTest(path=rel, start=start):
                part = flat(rel)
                part = part[part.index(start):][:2000]
                self.assertIn("route again", part)
                self.assertIn("before", part[:part.index("route again")])

    def test_a_session_profile_is_exported(self):
        for rel, text in docs():
            for m in re.finditer(r"FO_PROFILE=P", text):
                with self.subTest(path=rel, at=m.start()):
                    self.assertEqual(text[max(0, m.start() - 7):m.start()], "export ")
        from fo import HELP
        for cmd, text in HELP.items():
            self.assertNotRegex(text, r"(?<!export )FO_PROFILE=P", cmd)

    def test_the_question_count_is_two_for_frontier_and_up_to_four_with_a_cap(self):
        for rel in ("skills/frontier-orchestration/SKILL.md", "docs/how-it-works.md"):
            text = flat(rel)
            with self.subTest(path=rel):
                self.assertNotIn("asks Jev two questions per task and applies", text)  # the old words
                self.assertNotIn("It answers two questions for each task:", text)
                self.assertIn("up to four", text)
                self.assertIn("frontier", text)
        for rel, text in docs():
            t = " ".join(text.split())
            for phrase in ("two questions per task", "two questions for each task", "Two questions per route",
                           "engine two questions"):
                if phrase in t:
                    with self.subTest(path=rel, phrase=phrase):
                        near = t[max(0, t.index(phrase) - 300):t.index(phrase) + 300]
                        self.assertIn("up to four", near)


if __name__ == "__main__":
    unittest.main()
