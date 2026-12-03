"""Cross-vendor review round 4 of the policy change (rulings R5'', R1'', R2'', R3'').

R5'' (a): a candidate name is read exactly as the base commit 5eb77c4 reads it. The tests compare
today's fo_route with a frozen copy of the base file (tests/base_route_5eb77c4.py), not with a
second copy of the rule.
R5'' (b): one request per route. With cheap or fast the request also asks, per task, the choice
over each capped set; the stakes answer selects which choice answer counts.
No test calls a real vendor or a real judge: the judge is scripted (fo_jev.ask is replaced) or a
local HTTP server.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import itertools
import json
import os
import random
import subprocess
import sys
import unittest
from unittest import mock

from helpers import FO, SCRIPTS, Isolated, Server, read_text, run_fo
from test_policy import CONFIG, RUN, LedgerBase, jev_settings, pol, task_of, write_config
from test_policy_review2 import tri

import fo_config
import fo_jev
import fo_policy
import fo_route

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "base_route_5eb77c4.py")
FIXTURE_HEADER_LINES = 3
# sha256 of `git show 5eb77c4:skills/frontier-orchestration/scripts/fo_route.py`
BASE_SHA256 = "6b4987e11a7a833696338877b23196f2018f6d1b87bcd22a4da897a5d8eaa314"


def load_base():
    spec = importlib.util.spec_from_file_location("base_route_5eb77c4", FIXTURE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


BASE = load_base()
UNKNOWN = 5  # above every tier


def shipped() -> dict:
    with open(os.path.join(SCRIPTS, "..", "data", "roster.json"), encoding="utf-8") as f:
        return json.load(f)


# Roster overrides (the user's roster.json is merged the same way: fo_config.deep_merge).
OVERRIDES = {
    "shipped": {},
    # S1: a Claude entry keyed `sol` while the shipped Codex alias `sol` stays.
    "claude key sol": {"models": {"sol": {"vendor": "claude", "tier": "frontier", "description": "custom",
                                          "exact": "claude-custom-review"}}},
    # A1: the alias `opus` added to a Codex entry.
    "codex alias opus": {"models": {"gpt-6-astra": {"aliases": ["astra", "opus"]}}},
    # A2: an empty exact id.
    "empty exact": {"models": {"gpt-6-astra": {"exact": ""}}},
}
SPELLINGS = ["opus", "OPUS", " opus ", "claude-opus-5-5", "claude-custom-review", "sol", "SOL", "gpt-6.1-sol",
             "astra", "gpt-6-astra", "claude-fable-5-2", "fable", "sonnet", "terra", "", "mystery-model",
             "gpt-9-new", "jev", "jev-latest", "gemini-4-argon", "top"]
ATTRS = [{}, {"needs_independence": "YES", "producer_vendor": "claude"},
         {"needs_independence": "YES", "producer_vendor": "codex"},
         {"needs_independence": "yes", "producer_vendor": "gemini"}]


def rosters():
    for name, over in OVERRIDES.items():
        data = fo_config.deep_merge(shipped(), copy.deepcopy(over))
        yield name, fo_route.Roster(copy.deepcopy(data)), BASE.Roster(copy.deepcopy(data))


def outcome(fn, *args):
    """The result of a call, or the error class and text: two calls are equal when both are."""
    try:
        return "ok", fn(*args)
    except Exception as e:  # noqa: BLE001
        return type(e).__name__, str(e)


def base_tier(base_roster, name) -> int:
    """The tier rank by the rule of R5'': the entry that the BASE name rule gives, else unknown."""
    m = base_roster.models.get(base_roster.canonical(name)) or {}
    return fo_route.TIER_RANK.get(m.get("tier"), UNKNOWN)


class Judge:
    """A scripted judge in place of fo_jev.ask. `answer(qid, question)` gives each answer (None
    leaves it out). It counts the requests and keeps each one."""

    def __init__(self, answer):
        self.answer, self.requests = answer, []

    def __call__(self, settings, state, questions, key=None):
        self.requests.append(copy.deepcopy({"state": state, "questions": questions}))
        answers = {}
        for qid, q in questions.items():
            a = self.answer(qid, q)
            if a is not None:
                answers[qid] = a
        return {"answers": answers}


SETTINGS = {"backend": "custom", "base_url": "http://127.0.0.1:9", "model": "jev-latest"}


def run_route(module, spec, roster, answer, policy=None):
    judge = Judge(answer)
    with mock.patch.object(fo_jev, "ask", judge):
        kw = {} if policy is None else {"policy": policy}
        return outcome(module.route, spec, roster, SETTINGS, None, None, *([kw["policy"]] if kw else [])), judge


def base_keys(result, base_result):
    """Today's decisions cut to the keys that the base decisions have."""
    if result[0] != "ok" or base_result[0] != "ok":
        return result
    return "ok", {t: {k: d[k] for k in base_result[1][t]} for t, d in result[1].items()}


# ---------- R5'' (a): names are read as at the base ----------

class R5aBaseNames(unittest.TestCase):
    def test_the_fixture_is_the_base_file(self):
        with open(FIXTURE, "rb") as f:
            body = b"".join(f.readlines()[FIXTURE_HEADER_LINES:])
        self.assertEqual(hashlib.sha256(body).hexdigest(), BASE_SHA256)

    def test_vendor_entry_and_tier_equal_the_base_name_rule(self):
        for name, new, base in rosters():
            for s in SPELLINGS:
                with self.subTest(roster=name, spelling=s):
                    self.assertEqual(new.canonical(s), base.canonical(s))
                    self.assertEqual(new.vendor_of(s), base.vendor_of(s))
                    self.assertEqual(new.entry(s), base.entry(s))
                    self.assertEqual(new.cap_rank(s), base_tier(base, s))

    def test_the_independence_result_equals_the_base(self):
        lists = [[s] for s in SPELLINGS] + [["opus", "claude-opus-5-5"], ["sol", "gpt-6.1-sol"],
                                            ["claude-custom-review", "gpt-6-astra"], ["OPUS", "opus", "sonnet"],
                                            ["", "mystery-model", "jev"]]
        for (name, new, base), cands, attrs in itertools.product(list(rosters()), lists, ATTRS):
            a = {"candidates": cands, **attrs}
            for enabled in (None, {"claude", "codex", "gemini"}, {"codex"}):
                with self.subTest(roster=name, candidates=cands, attrs=attrs, enabled=enabled):
                    self.assertEqual(outcome(fo_route.independent_candidates, new, "t", a, enabled),
                                     outcome(BASE.independent_candidates, base, "t", a, enabled))

    def test_the_reject_result_equals_the_base(self):
        """frontier: the whole decision equals the base. cheap and fast: a base REJECT stays a REJECT
        with the same shown model; any other REJECT is only a pick that the cap removed."""
        lists = [["opus", "gpt-6-astra", "sonnet"], ["gpt-6-astra"], ["claude-custom-review", "sol", "haiku"]]
        for (name, new, base), cands, raw, stakes in itertools.product(list(rosters()), lists, SPELLINGS, (0.3, 0.7)):
            spec = {"tasks": {"t": {"candidates": cands}}}

            def answer(qid, q):
                return {"noul": stakes} if q["type"] == "noul" else {"choice": raw, "confidence": 0.95}
            want, _ = run_route(BASE, spec, base, answer)
            for profile in fo_policy.PROFILES_ORDER:
                with self.subTest(roster=name, candidates=cands, pick=raw, stakes=stakes, profile=profile):
                    got, judge = run_route(fo_route, spec, new, answer, pol(profile))
                    self.assertEqual(len(judge.requests), 1)
                    if profile == "frontier":
                        self.assertEqual(base_keys(got, want), want)
                        continue
                    self.assertEqual(got[0], want[0])
                    g, w = got[1]["t"], want[1]["t"]
                    if w["decision"] == "REJECT":
                        self.assertEqual((g["decision"], g["model"]), ("REJECT", w["model"]))
                    elif g["decision"] == "REJECT":  # the base pick is allowed; the cap removed it
                        cap = fo_policy.tier_cap(pol(profile), stakes)
                        self.assertGreater(base_tier(base, w["model"]), fo_route.TIER_RANK[cap])
                        self.assertIn("removed it", g["why"])

    def test_the_reviewer_findings_now_route_as_the_base(self):
        indep = {"needs_independence": "YES", "producer_vendor": "claude"}
        cases = [("S1", "claude key sol", ["claude-custom-review"], indep, "claude-custom-review"),
                 ("A1", "codex alias opus", ["claude-opus-5-5"], indep, "claude-opus-5-5"),
                 ("A2", "empty exact", ["gpt-6-astra"], {}, "")]
        for tag, over, cands, attrs, raw in cases:
            new, base = [r for r in rosters() if r[0] == over][0][1:]
            spec = {"tasks": {"t": {"candidates": cands, **attrs}}}

            def answer(qid, q):
                return {"noul": 0.75} if q["type"] == "noul" else {"choice": raw, "confidence": 0.95}
            want, _ = run_route(BASE, spec, base, answer)
            for profile in fo_policy.PROFILES_ORDER:
                with self.subTest(finding=tag, profile=profile):
                    got, _ = run_route(fo_route, spec, new, answer, pol(profile))
                    self.assertEqual(got[0], want[0])
                    if want[0] == "ok":
                        self.assertEqual(got[1]["t"]["decision"], want[1]["t"]["decision"])
                    off = outcome(fo_route.route, spec, new, {"backend": "off"}, None, None, pol(profile))
                    self.assertEqual(off[0], outcome(BASE.route, spec, base, {"backend": "off"})[0])
        self.assertEqual(want[1]["t"]["decision"], "REJECT")  # the last case, A2: REJECT at base


# ---------- R5'' (b): one request ----------

def by_task(table):
    """A judge answer per question from table[task] = (stakes, {question prefix: (pick, conf)})."""
    def answer(qid, q):
        stakes, picks = table[task_of(qid)]
        if q["type"] == "noul":
            return {"noul": stakes}
        prefix = qid[:-len(task_of(qid))]
        if prefix not in picks:
            return None if picks.get("omit") else {"choice": next(iter(q["criteria"])), "confidence": 0.95}
        p, c = picks[prefix]
        return {"choice": p, "confidence": c}
    return answer


class R5bOneRequest(unittest.TestCase):
    def roster(self):
        return fo_route.Roster(shipped())

    def test_frontier_request_body_and_decision_equal_the_base(self):
        indep = {"tasks": {"rev": {"what": "review", "needs_independence": "YES", "producer_vendor": "claude",
                                   "candidates": ["gpt-6-astra", "gpt-6.1-sol", "opus", "gemini-4-argon"]},
                           "fmt": {"what": "format", "verifiable_by_code": "FULLY",
                                   "candidates": ["haiku", "sonnet", "jev"]}}}
        for name, spec in (("demo", fo_route.DEMO), ("independence", indep)):
            for stakes, conf in ((0.3, 0.95), (0.7, 0.5), (0.9, 0.99)):
                bodies, decisions = [], []
                for module, kw in ((BASE, {}), (fo_route, {"policy": pol("frontier")})):
                    with Isolated(), Server(lambda path, body, h: (200, {"answers": {
                            q: ({"noul": stakes} if v["type"] == "noul" else
                                {"choice": list(v["criteria"])[-1], "confidence": conf})
                            for q, v in body["questions"].items()}})) as srv:
                        decisions.append(module.route(spec, module.Roster(shipped()), jev_settings(srv.url), **kw))
                        self.assertEqual(len(srv.requests), 1)
                        bodies.append(json.dumps(srv.requests[0]["body"]))
                with self.subTest(spec=name, stakes=stakes):
                    self.assertEqual(bodies[1], bodies[0])  # the whole body, key order too
                    self.assertEqual(base_keys(("ok", decisions[1]), ("ok", decisions[0]))[1], decisions[0])
            off_base = BASE.route(spec, BASE.Roster(shipped()), {"backend": "off"})
            off_new = fo_route.route(spec, self.roster(), {"backend": "off"}, policy=pol("frontier"))
            self.assertEqual(base_keys(("ok", off_new), ("ok", off_base))[1], off_base)

    def test_cheap_and_fast_make_exactly_one_request(self):
        rng = random.Random(4)
        pool = ["fable", "opus", "sonnet", "haiku", "gpt-6.1-sol", "terra", "luna", "jev", "gpt-9-new"]
        outcomes = set()
        for profile, n in itertools.product(("cheap", "fast"), (1, 3)):
            for k in range(60):
                spec = {"tasks": {f"t{i}": {"candidates": rng.sample(pool, rng.randint(1, 4))} for i in range(n)}}

                def answer(qid, q):
                    r = rng.random()
                    if r < 0.05:
                        return None  # left out
                    if q["type"] == "noul":
                        return {"noul": rng.choice([0.0, 0.2, 0.49, 0.5, 0.7, 0.8, 1.0])}
                    if r < 0.08:
                        return {"choice": "opus", "confidence": "high"}  # malformed
                    return {"choice": rng.choice(list(q["criteria"]) + ["haiku", "", "fable"]),
                            "confidence": rng.choice([0.3, 0.79, 0.8, 0.99])}
                with self.subTest(profile=profile, tasks=n, k=k):
                    got, judge = run_route(fo_route, spec, self.roster(), answer, pol(profile))
                    self.assertEqual(len(judge.requests), 1)
                    outcomes.add(got[0] if got[0] != "ok" else
                                 "ok " + ",".join(sorted({d["decision"] for d in got[1].values()})))
        # Not vacuous: errors, REJECT, ESCALATE and act all came from the one request.
        self.assertIn("RouteError", outcomes)
        self.assertTrue(any("REJECT" in o for o in outcomes) and any("ESCALATE" in o for o in outcomes), outcomes)

    def test_the_choice_that_matches_the_stakes_is_used(self):
        # cheap, fable opus sonnet: below 0.50 the cap is mid (sonnet), at or above it frontier (opus, sonnet).
        cands = ["fable", "opus", "sonnet"]
        picks = {"route_": ("fable", 0.5), "capped_low_": ("sonnet", 0.99), "capped_high_": ("opus", 0.97)}
        for stakes, want in ((0.3, ("sonnet", 0.99, "act")), (0.49, ("sonnet", 0.99, "act")),
                             (0.5, ("opus", 0.97, "ESCALATE")), (0.9, ("opus", 0.97, "ESCALATE"))):
            with self.subTest(stakes=stakes):
                got, judge = run_route(fo_route, {"tasks": {"t": {"candidates": cands}}}, self.roster(),
                                       by_task({"t": (stakes, picks)}), pol("cheap"))
                d = got[1]["t"]
                self.assertEqual(len(judge.requests), 1)
                self.assertEqual(sorted(judge.requests[0]["questions"]),
                                 ["capped_high_t", "capped_low_t", "route_t", "stakes_t"])
                self.assertEqual((d["model"], d["confidence"], d["decision"]), want)
                self.assertTrue(d["why"].startswith(f"confidence {want[1]:.2f} clears"), d["why"])
                if want[2] == "ESCALATE":  # the floor: the near-tie over every candidate
                    self.assertIn("without the tier cap: ESCALATE", d["why"])

    def test_the_floor_and_reject_hold(self):
        cands = ["fable", "opus", "sonnet"]
        cases = [  # (uncapped answer, capped answers, stakes, decision)
            (("haiku", 0.99), ("sonnet", 0.99), ("opus", 0.99), 0.3, "REJECT"),  # not a candidate: as at base
            (("fable", 0.99), ("fable", 0.99), ("fable", 0.99), 0.7, "REJECT"),  # capped pick outside its set
            (("fable", 0.4), ("sonnet", 0.99), ("opus", 0.99), 0.7, "ESCALATE"),  # the floor
            (("fable", 0.4), ("sonnet", 0.99), ("opus", 0.99), 0.3, "act"),  # low stakes: a tie is harmless
        ]
        for free, low, high, stakes, want in cases:
            for profile in ("cheap", "fast"):
                with self.subTest(free=free, stakes=stakes, profile=profile):
                    picks = {"route_": free, "capped_low_": low, "capped_high_": high}
                    got, _ = run_route(fo_route, {"tasks": {"t": {"candidates": cands}}}, self.roster(),
                                       by_task({"t": (stakes, picks)}), pol(profile))
                    self.assertEqual(got[1]["t"]["decision"], want)

    def test_task_order_does_not_change_any_decision(self):
        tasks = {"a": {"candidates": ["fable", "opus", "sonnet"]}, "b": {"candidates": ["fable", "opus"]},
                 "c": {"candidates": ["opus", "haiku", "gpt-6.1-sol"]}}
        tables = [
            {"a": (0.3, {"route_": ("fable", 0.9), "capped_low_": ("sonnet", 0.9)}),
             "b": (0.7, {"route_": ("sonnet", 0.9), "capped_low_": ("opus", 0.95)}),
             "c": (0.8, {"route_": ("opus", 0.5)})},
            {"a": (0.6, {"route_": ("opus", 0.9), "capped_high_": ("fable", 0.9)}),
             "b": (0.2, {"route_": ("fable", 0.9), "capped_low_": ("opus", 0.6)}),
             "c": (0.4, {"route_": ("haiku", 0.9), "capped_low_": ("gpt-6.1-sol", 0.99)})},
            # b leaves out the capped answer that its stakes select: the route fails, in every order.
            {"a": (0.3, {"route_": ("haiku", 0.9)}), "b": (0.7, {"route_": ("fable", 0.9), "omit": True}),
             "c": (0.4, {"route_": ("opus", 0.9)})},
        ]
        for n, table in enumerate(tables):
            for profile in ("cheap", "fast"):
                results = []
                for order in itertools.permutations(tasks):
                    spec = {"tasks": {t: tasks[t] for t in order}}
                    got, judge = run_route(fo_route, spec, self.roster(), by_task(table), pol(profile))
                    self.assertEqual(len(judge.requests), 1)
                    results.append(got if got[0] != "ok" else ("ok", {t: got[1][t] for t in sorted(got[1])}))
                with self.subTest(table=n, profile=profile):
                    self.assertEqual([r for r in results if r != results[0]], [])
                    if n == 2:
                        self.assertEqual(results[0], ("RouteError",
                                                      "invalid judge reply: missing or malformed answers for task b"))
                    else:
                        self.assertEqual(results[0][0], "ok")

    def test_a_failed_request_is_the_base_failure(self):
        """One request, so the failure is the base's: a missing answer, a malformed answer and a
        transport error end the route with no decision (exit 1)."""
        spec = {"tasks": {"A": {"candidates": ["fable", "opus"]}, "B": {"candidates": ["fable", "opus"]}}}
        table = {"A": (0.7, {"route_": ("haiku", 0.9)}), "B": (0.7, {"route_": ("opus", 0.9), "omit": True})}
        got, judge = run_route(fo_route, spec, self.roster(), by_task(table), pol("cheap"))
        self.assertEqual((got[0], len(judge.requests)), ("RouteError", 1))
        with Isolated() as iso, Server(lambda path, body, h: (500, {"detail": "down"})) as srv:
            with open(os.path.join(iso.home, "spec.json"), "w", encoding="utf-8") as f:
                json.dump(spec, f)
            env = {"FO_JEV_BACKEND": "custom", "FO_JEV_BASE_URL": srv.url, "FO_PROFILE": "cheap"}
            p = run_fo(iso.home, "route", "spec.json", "--json", env_extra=env)
            self.assertEqual((p.returncode, p.stdout, len(srv.requests)), (1, "", 1))
            self.assertTrue(p.stderr.startswith("route failed: "), p.stderr)
        self.assertFalse(hasattr(fo_route, "PartialRoute"))


# ---------- R1'': the location is exact text; lines come from splitlines() ----------

class R1ExactLocation(unittest.TestCase):
    def test_round4_triage_inputs(self):
        d = tri([("a", "FINDING | high | pre-existing | app.py:0000000001 | Stale reads\nVERDICT | approve\n")])
        self.assertEqual(([(i["file"], i["line"]) for i in d["owner_decision"]], d["fix_now"], d["files"][0]["verdict"]),
                         ([("app.py", "0000000001")], [], "approve"))
        d = tri([("a", "FINDING | high | pre-existing | src/cache.py:0000000012 | Stale reads\nVERDICT | approve\n")])
        self.assertEqual([i["line"] for i in d["owner_decision"]], ["0000000012"])
        d = tri([("a", "FINDING | high | introduced | app.py:01 | A\nFINDING | low | introduced | app.py:1 | B\n"
                       "VERDICT | request_changes\n")])
        self.assertEqual(([(i["line"], i["title"]) for i in d["fix_now"]], [(i["line"], i["title"]) for i in d["deferred"]]),
                         ([("01", "A")], [("1", "B")]))
        long = "9" * 4400  # longer than int() takes on Python 3.11+
        d = tri([("a", f"FINDING | high | introduced | app.py:{long} | big\nVERDICT | request_changes\n")])
        self.assertEqual([i["line"] for i in d["fix_now"]], [long])
        for sep in ("\r", "\r\n", "\n", " "):
            with self.subTest(sep=repr(sep)):
                d = tri([("a", f"VERDICT | approve{sep}VERDICT | approve")])
                self.assertEqual((d["files"][0]["verdict"], d["fix_now"]), ("approve", []))


# ---------- R2'': setup applies the policy flags first ----------

class R2SetupFlagsFirst(unittest.TestCase):
    ARGS = ("setup", "--jev", "off", "--providers", "claude", "--telemetry", "no", "--non-interactive")

    def test_a_bad_stored_value_that_a_flag_replaces(self):
        with Isolated() as iso:
            write_config(iso.home, {"policy": {"fix_floor": "urgent"}})
            p = run_fo(iso.home, "setup", "--fix-floor", "high", *self.ARGS[1:])
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(json.loads(read_text(os.path.join(iso.home, CONFIG)))["policy"]["fix_floor"], "high")
            self.assertIn("fix floor high", p.stdout)
            write_config(iso.home, {"policy": {"max_rounds": 99, "profile": "gold"}})
            p = run_fo(iso.home, "setup", "--max-rounds", "4", "--profile", "fast", *self.ARGS[1:])
            self.assertEqual(p.returncode, 0, p.stderr)

    def test_a_bad_stored_value_that_no_flag_replaces(self):
        with Isolated() as iso:
            path = write_config(iso.home, {"policy": {"fix_floor": "urgent"}})
            before = read_text(path)
            for extra in ((), ("--max-rounds", "4"), ("--profile", "cheap")):
                with self.subTest(extra=extra):
                    p = run_fo(iso.home, *self.ARGS, *extra)
                    self.assertEqual(p.returncode, 1)
                    self.assertTrue(p.stderr.startswith("config error: "), p.stderr)
                    self.assertNotIn("fo.py failed", p.stderr)
                    self.assertNotIn("Traceback", p.stderr)
                    self.assertEqual(read_text(path), before)


# ---------- R3'': a refusal under the lock does not say "Nothing was written" ----------

PATCHED = ("import sys; sys.path.insert(0, sys.argv[1]); import fo_lessons; "
           "fo_lessons.kept_reason = lambda *a: True; import fo; sys.exit(fo.run(sys.argv[2:]))")


class R3RefusalUnderTheLock(LedgerBase):
    def test_the_check_under_the_lock_says_the_round_was_not_recorded(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 5):
                self.round(iso.home, n)  # frontier: cap 6, so round 4 has no reason
            before = read_text(self.note(iso.home))
            # The pre-check sees a reason (as if a concurrent writer removed it after the read).
            env = dict(os.environ, FO_PROFILE="cheap")
            p = subprocess.run([sys.executable, "-I", "-c", PATCHED, SCRIPTS, "lessons", "run-round", RUN, "--round", "4",
                                "--reviewer", "codex", "--verdict", "approve", "--cause", "fix_regression", "--replace"],
                               capture_output=True, text=True, env=env, cwd=iso.home, timeout=60)
            self.assertEqual(p.returncode, 1, p.stderr)
            self.assertTrue(p.stderr.startswith("STOP: round 4 is above the round cap 3"), p.stderr)
            self.assertIn("The round was not recorded.", p.stderr)
            self.assertNotIn("Nothing was written", p.stderr)
            self.assertEqual(read_text(self.note(iso.home)), before)
            p = self.round(iso.home, 4, "--replace", env={"FO_PROFILE": "cheap"}, ok=False)  # the pre-check
            self.assertIn("Nothing was written.", p.stderr)


if __name__ == "__main__":
    unittest.main()
