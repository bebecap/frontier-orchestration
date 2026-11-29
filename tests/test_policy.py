"""Policy profiles (cheap, fast, frontier), the round cap and the fix priority.

The profile table lives in fo_policy. These tests check the table and the config section, the
`fo.py policy` and `fo.py triage` commands, the tier and effort caps of `fo.py route` on both judge
paths (the local heuristic and a real local Jev server), the round cap of `fo.py review` and of
`fo.py lessons run-round`, the setup and installer surface, the docs table, and that none of it
sends a new telemetry event. Vendor CLIs are fake shell scripts; no test calls a real vendor.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from helpers import FO, ROOT, SKILL, Isolated, Server, clean_env, read_json, read_text, run_fo

import fo_config
import fo_lessons
import fo_policy
import fo_review
import fo_route
import fo_telemetry

RUN = "2026-11-20-demo-cache"
CONFIG = os.path.join(".config", "frontier-orchestration", "config.json")
DEBUG = "telemetry debug (not sent): "

# sha256 of the telemetry files at the base commit of this change (5eb77c4). They must not change.
BASE_SHA256 = {
    os.path.join("skills", "frontier-orchestration", "scripts", "fo_telemetry.py"):
        "2c14afb4d951a01c8d70d4abd439b6e1b1bd92ecb1838072a9c72f06d5aca9bc",
    os.path.join("skills", "frontier-orchestration", "scripts", "fo_telemetry_send.py"):
        "a027c05ab93dd725f8df02fba5250551c64d2d97c0abe1e770377c8cb6ea029f",
    os.path.join("collector", "schema-v5.json"):
        "0de5a368f9d3a0a9e5ed2561f1387f7f1e30ea86afcb844687cdaa6059a5b36f",
}


# Copied from tests/test_telemetry_events.py (not imported: the lanes stay apart).
def events(stderr: str) -> list:
    return [json.loads(line[len(DEBUG):]) for line in stderr.splitlines() if line.startswith(DEBUG)]


def run_dbg(home: str, *argv, env: dict | None = None, stdin: str = "") -> subprocess.CompletedProcess:
    return run_fo(home, *argv, env_extra={"FO_TELEMETRY_DEBUG": "1", "FO_JEV_BACKEND": "off", **(env or {})},
                  stdin=stdin)


def content(props: dict) -> dict:
    return {k: v for k, v in props.items() if not k.startswith("$") and k != "schema"}


def pol(profile="frontier", **section):
    """The resolved policy of a profile, with optional config knobs."""
    cfg = {"policy": {"profile": profile, "max_rounds": None, "fix_floor": None, "fix_order": None, **section}}
    return fo_policy.resolve(cfg, {})


def write_config(home: str, data: dict) -> str:
    path = os.path.join(home, CONFIG)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"version": fo_config.SCHEMA_VERSION, **data}, f)
    return path


def roster():
    with Isolated():
        return fo_route.Roster(fo_config.roster())


# ---------- T1 table and config ----------

class TableAndConfig(unittest.TestCase):
    def test_profiles_have_every_knob(self):
        keys = [set(row) for row in fo_policy.PROFILES.values()]
        self.assertEqual(keys[0], keys[1])
        self.assertEqual(keys[1], keys[2])
        self.assertEqual(set(fo_policy.PROFILES), set(fo_policy.PROFILES_ORDER))
        self.assertGreaterEqual(keys[0], set(fo_policy.KNOBS) | {"max_rounds", "fix_floor", "fix_order"})

    def test_low_tier_line_equals_route_floor(self):
        self.assertEqual(fo_policy.LOW_TIER_LINE, fo_route.STAKES_FLOOR)
        self.assertEqual(fo_policy.TIER_RANK, fo_route.TIER_RANK)

    def test_max_round_equals_ledger(self):
        self.assertEqual(fo_policy.MAX_ROUND, fo_lessons.MAX_ROUND)

    def test_fo_policy_imports_no_fo_module(self):
        src = read_text(os.path.join(SKILL, "scripts", "fo_policy.py"))
        self.assertNotRegex(src, r"(?m)^\s*(import|from)\s+fo_")
        self.assertNotIn("record(", src)

    def test_default_config_has_policy_section(self):
        self.assertEqual(fo_config.DEFAULTS["policy"],
                         {"profile": "frontier", "max_rounds": None, "fix_floor": None, "fix_order": None})
        with Isolated():
            self.assertEqual(fo_config.load()["policy"]["profile"], "frontier")

    def test_validate_rejects_each_bad_value(self):
        cases = [
            ({"profile": "x"}, "policy.profile must be cheap, fast or frontier, not 'x'"),
            ({"max_rounds": 0}, "policy.max_rounds must be a whole number from 1 to 50, or null for the profile default"),
            ({"max_rounds": 51}, "policy.max_rounds must be a whole number from 1 to 50"),
            ({"max_rounds": True}, "policy.max_rounds must be a whole number from 1 to 50"),
            ({"max_rounds": "3"}, "policy.max_rounds must be a whole number from 1 to 50"),
            ({"fix_floor": "top"}, "policy.fix_floor must be blocker, high, medium or low, or null for the profile default"),
            ({"fix_order": ["introduced"]}, "policy.fix_order must list introduced and pre-existing, each once, or be null"),
            ({"fix_order": ["introduced", "introduced"]}, "policy.fix_order must list introduced and pre-existing"),
            ({"fix_order": ["x", "y"]}, "policy.fix_order must list introduced and pre-existing"),
            ({"color": "red"}, "policy.color is not a known key; see fo.py policy"),
        ]
        for section, msg in cases:
            with self.subTest(section=section):
                cfg = fo_config.deep_merge(fo_config.DEFAULTS, {"policy": section})
                with self.assertRaises(fo_config.ConfigError) as cm:
                    fo_config.validate(cfg)
                self.assertIn(msg, str(cm.exception))
        for ok in ({"profile": None}, {"max_rounds": 1}, {"max_rounds": 50}, {"fix_floor": "low"},
                   {"fix_order": ["pre-existing", "introduced"]}):
            fo_config.validate(fo_config.deep_merge(fo_config.DEFAULTS, {"policy": ok}))

    def test_config_set_policy_keys(self):
        with Isolated() as iso:
            for key, value in (("policy.profile", "cheap"), ("policy.max_rounds", "4"),
                               ("policy.fix_order", '["pre-existing","introduced"]'), ("policy.fix_floor", "null")):
                p = run_fo(iso.home, "config", "set", key, value)
                self.assertEqual(p.returncode, 0, p.stderr)
            got = {k: json.loads(run_fo(iso.home, "config", "get", f"policy.{k}").stdout)
                   for k in ("profile", "max_rounds", "fix_order", "fix_floor")}
            self.assertEqual(got, {"profile": "cheap", "max_rounds": 4, "fix_order": ["pre-existing", "introduced"],
                                   "fix_floor": None})
            p = run_fo(iso.home, "config", "set", "policy.max_rounds", "99")
            self.assertEqual(p.returncode, 1)
            self.assertIn("policy.max_rounds must be a whole number from 1 to 50", p.stderr)

    def test_fo_profile_env_overrides_config_and_flag_wins(self):
        with Isolated() as iso:
            def source(env=None, flag=None):
                os.environ.pop("FO_PROFILE", None)
                os.environ.update(env or {})
                p = fo_policy.resolve(fo_config.load(), os.environ, flag)
                return p["profile"], p["source"]
            self.assertEqual(source(), ("frontier", "default"))
            write_config(iso.home, {"policy": {"profile": "fast"}})
            self.assertEqual(source(), ("fast", "config"))
            self.assertEqual(source({"FO_PROFILE": " Cheap "}), ("cheap", "env"))
            self.assertEqual(source({"FO_PROFILE": "cheap"}, "frontier"), ("frontier", "flag"))
            self.assertEqual(source({"FO_PROFILE": "  "}), ("fast", "config"))

    def test_invalid_fo_profile_is_a_config_error(self):
        with Isolated() as iso:
            p = run_fo(iso.home, "policy", env_extra={"FO_PROFILE": "luxury"})
            self.assertEqual(p.returncode, 1)
            self.assertEqual(p.stderr.strip(), "config error: FO_PROFILE must be cheap, fast or frontier, not 'luxury'")

    def test_explicit_knob_wins_over_profile_default(self):
        self.assertEqual(pol("frontier", max_rounds=10)["max_rounds_source"], "config")
        with Isolated() as iso:
            write_config(iso.home, {"policy": {"max_rounds": 10}})
            p = fo_policy.resolve(fo_config.load(), os.environ, "cheap")
        self.assertEqual((p["profile"], p["max_rounds"], p["max_rounds_source"]), ("cheap", 10, "config"))
        self.assertEqual((p["fix_floor"], p["fix_floor_source"]), ("high", "profile"))


# ---------- T2 fo.py policy ----------

POLICY_TEXT_DEFAULT = """policy: profile frontier (from default)
  highest tier when stakes < 0.50: any
  highest tier when stakes >= 0.50: any
  reviewers when the route says two: 2
  effort cap: none
  review timeout: 1800 s
  max rounds: 6 (profile default)
  fix floor: medium (profile default); on the last round: high
  list order: introduced, pre-existing; then blocker, high, medium, low
  pre-existing findings: never fixed in the loop; blocker or high go to the owner (owner decision)
  FO_PROFILE applies on top of the config file; fo.py config get and show do not show it
next: pass --round N to fo.py review; run fo.py triage on the answers
"""

POLICY_TEXT_CHEAP = """policy: profile cheap (from config)
  highest tier when stakes < 0.50: mid
  highest tier when stakes >= 0.50: frontier
  reviewers when the route says two: 1 (2 when stakes >= 0.80)
  effort cap: medium (high when stakes >= 0.80)
  review timeout: 1800 s
  max rounds: 3 (profile default)
  fix floor: high (profile default); on the last round: high
  list order: introduced, pre-existing; then blocker, high, medium, low
  pre-existing findings: never fixed in the loop; blocker or high go to the owner (owner decision)
  FO_PROFILE applies on top of the config file; fo.py config get and show do not show it
next: pass --round N to fo.py review; run fo.py triage on the answers
"""


class PolicyCommand(unittest.TestCase):
    def test_policy_text_default(self):
        with Isolated() as iso:
            p = run_fo(iso.home, "policy")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout, POLICY_TEXT_DEFAULT)
            self.assertFalse(os.path.exists(os.path.join(iso.home, CONFIG)), "policy wrote a config")
            write_config(iso.home, {"policy": {"profile": "cheap"}})
            self.assertEqual(run_fo(iso.home, "policy").stdout, POLICY_TEXT_CHEAP)

    def test_policy_json_keys(self):
        keys = ["profile", "source", "knobs", "max_rounds", "max_rounds_source", "fix_floor", "fix_floor_source",
                "last_round_floor", "fix_order", "fix_order_source", "severities", "stakes_lines"]
        with Isolated() as iso:
            for name, row in fo_policy.PROFILES.items():
                with self.subTest(profile=name):
                    p = run_fo(iso.home, "policy", "--profile", name, "--json")
                    self.assertEqual(p.returncode, 0, p.stderr)
                    d = json.loads(p.stdout)
                    self.assertEqual(list(d), keys)
                    self.assertEqual(d["knobs"], {k: row[k] for k in fo_policy.KNOBS})
                    self.assertEqual((d["profile"], d["source"], d["max_rounds"], d["fix_floor"], d["fix_order"]),
                                     (name, "flag", row["max_rounds"], row["fix_floor"], row["fix_order"]))
                    self.assertEqual(d["last_round_floor"], "high")
                    self.assertEqual(d["severities"], ["blocker", "high", "medium", "low"])
                    self.assertEqual(d["stakes_lines"], [0.5, 0.8])

    def test_policy_bad_profile_refused(self):
        with Isolated() as iso:
            p = run_fo(iso.home, "policy", "--profile", "gold")
            self.assertEqual((p.returncode, p.stdout), (1, ""))
            self.assertEqual(p.stderr.strip(), "policy refused: --profile must be cheap, fast or frontier")
            p = run_fo(iso.home, "policy", "--bogus")
            self.assertEqual(p.returncode, 1)
            self.assertEqual(p.stderr.strip(), "policy refused: unknown argument number 1; run fo.py policy --help")


# ---------- T3 route ----------

QUESTION_PREFIXES = ("route_", "stakes_", "capped_low_", "capped_high_")


def task_of(qid: str) -> str:
    """The task id of a route question key (route_T, stakes_T, capped_low_T, capped_high_T)."""
    return next(qid[len(p):] for p in QUESTION_PREFIXES if qid.startswith(p))


def judge(stakes: dict, picks: dict | None = None, confidence: float = 0.95):
    """A System One server: stakes[task] for each stakes_ question, picks[task] (or the first
    option) for each choice question of the task. It answers only the questions it was asked."""
    picks = picks or {}

    def reply(path, body, headers):
        if path != "/v1/systemone":
            return 404, {"detail": "not found"}
        answers = {}
        for qid, q in body["questions"].items():
            if q["type"] == "noul":
                answers[qid] = {"noul": stakes[task_of(qid)]}
            else:
                answers[qid] = {"choice": picks.get(task_of(qid), next(iter(q["criteria"]))), "confidence": confidence}
        return 200, {"model": body.get("model"), "answers": answers}

    return reply


def jev_settings(url: str) -> dict:
    return {"backend": "custom", "base_url": url, "model": "jev-latest", "key_required": False, "timeout_s": 10}


NEW_KEYS = ["profile", "tier_cap", "reviewers", "max_rounds", "fix_floor"]


class RouteCaps(unittest.TestCase):
    def jev_route(self, spec, stakes, policy, picks=None, confidence=0.95):
        warnings = []
        with Isolated(), Server(judge(stakes, picks, confidence)) as srv:
            out = fo_route.route(spec, roster(), jev_settings(srv.url), warn=warnings.append, policy=policy)
            return out, srv.requests, warnings

    def test_frontier_profile_is_today(self):
        base = fo_route.route(fo_route.DEMO, roster(), {"backend": "off"})
        capped = fo_route.route(fo_route.DEMO, roster(), {"backend": "off"}, policy=pol("frontier"))
        for tid, d in base.items():
            self.assertEqual({k: capped[tid][k] for k in d}, d)
            self.assertEqual(list(capped[tid])[len(d):], NEW_KEYS)
        spec = {"tasks": {"a": {"candidates": ["fable", "opus", "sonnet"]}}}
        old, reqs_old, _ = self.jev_route(spec, {"a": 0.3}, None)
        new, reqs_new, _ = self.jev_route(spec, {"a": 0.3}, pol("frontier"))
        self.assertEqual((len(reqs_old), len(reqs_new)), (1, 1))
        # The whole request body (state and questions): the frontier profile sends today's request.
        self.assertEqual(reqs_old[0]["body"], reqs_new[0]["body"])
        self.assertEqual({k: new["a"][k] for k in old["a"]}, old["a"])

    def test_route_json_gains_policy_keys(self):
        with Isolated() as iso:
            p = run_fo(iso.home, "route", "--demo", "--json", env_extra={"FO_JEV_BACKEND": "off"})
            self.assertEqual(p.returncode, 0, p.stderr)
            for tid, d in json.loads(p.stdout).items():
                with self.subTest(task=tid):
                    self.assertEqual(list(d)[-5:], NEW_KEYS)
                    self.assertEqual((d["profile"], d["max_rounds"], d["fix_floor"], d["tier_cap"]),
                                     ("frontier", 6, "medium", None))

    def test_route_text_policy_line(self):
        with Isolated() as iso:
            p = run_fo(iso.home, "route", "--demo", "--profile", "cheap", env_extra={"FO_JEV_BACKEND": "off"})
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout.splitlines()[-1],
                             "policy: profile cheap (flag); review two = 1 reviewer (2 when stakes >= 0.80); "
                             "max rounds 3; fix floor high")
            p = run_fo(iso.home, "route", "--demo", env_extra={"FO_JEV_BACKEND": "off", "FO_PROFILE": "fast"})
            self.assertEqual(p.stdout.splitlines()[-1],
                             "policy: profile fast (env); review two = 2 reviewers; max rounds 3; fix floor high")

    def test_profile_flag_is_not_read_as_spec(self):
        with Isolated() as iso:
            with open(os.path.join(iso.home, "spec.json"), "w", encoding="utf-8") as f:
                json.dump({"tasks": {"t": {"candidates": ["opus", "sonnet"], "verifiable_by_code": "FULLY"}}}, f)
            for argv in (("--profile", "cheap", "spec.json"), ("spec.json", "--profile", "cheap")):
                p = run_fo(iso.home, "route", *argv, "--json", env_extra={"FO_JEV_BACKEND": "off"})
                self.assertEqual(p.returncode, 0, p.stderr)
                d = json.loads(p.stdout)["t"]
                self.assertEqual((d["model"], d["profile"]), ("sonnet", "cheap"))
            p = run_fo(iso.home, "route", "--demo", "--profile", "gold", env_extra={"FO_JEV_BACKEND": "off"})
            self.assertEqual(p.returncode, 1)
            self.assertEqual(p.stderr.strip(), "route failed: --profile must be cheap, fast or frontier")

    def test_profile_equals_form_read_and_second_profile_refused(self):
        """Ruling R2: `--profile=cheap` is read as `--profile cheap` (round 1 refused it)."""
        with Isolated() as iso:
            with open(os.path.join(iso.home, "spec.json"), "w", encoding="utf-8") as f:
                json.dump({"tasks": {"t": {"candidates": ["opus", "sonnet"], "verifiable_by_code": "FULLY"}}}, f)
            env = {"FO_JEV_BACKEND": "off"}
            eq = run_fo(iso.home, "route", "--demo", "--profile=cheap", "--json", env_extra=env)
            sp = run_fo(iso.home, "route", "--demo", "--profile", "cheap", "--json", env_extra=env)
            self.assertEqual((eq.returncode, eq.stdout), (sp.returncode, sp.stdout))
            self.assertEqual(json.loads(eq.stdout)["repo_sweep"]["profile"], "cheap")
            p = run_fo(iso.home, "route", "--profile", "cheap", "--profile", "fast", "spec.json", env_extra=env)
            self.assertEqual((p.returncode, p.stdout, p.stderr.strip()),
                             (1, "", "route failed: --profile is given more than once"))

    def test_cheap_caps_heuristic_low_stakes(self):
        spec = {"tasks": {"t": {"candidates": ["opus", "sonnet"], "verifiable_by_code": "FULLY"}}}
        warnings = []
        d = fo_route.route(spec, roster(), {"backend": "off"}, warn=warnings.append, policy=pol("cheap"))["t"]
        self.assertLess(d["stakes"], 0.5)
        self.assertEqual((d["model"], d["tier_cap"]), ("sonnet", "mid"))
        self.assertEqual(warnings, ["capped: t: candidate opus is tier frontier, above the cap mid of profile cheap"])
        with Isolated() as iso:
            with open(os.path.join(iso.home, "spec.json"), "w", encoding="utf-8") as f:
                json.dump(spec, f)
            p = run_fo(iso.home, "route", "spec.json", "--profile", "cheap", env_extra={"FO_JEV_BACKEND": "off"})
            self.assertIn("capped: t: candidate opus is tier frontier, above the cap mid of profile cheap", p.stderr)

    def test_cheap_caps_top_at_high_stakes(self):
        spec = {"tasks": {"t": {"candidates": ["fable", "opus"], "verifiable_by_code": "no",
                                "output_kind": "prose"}}}
        free = fo_route.route(spec, roster(), {"backend": "off"})["t"]
        self.assertEqual(free["model"], "fable")
        d = fo_route.route(spec, roster(), {"backend": "off"}, policy=pol("cheap"))["t"]
        self.assertGreaterEqual(d["stakes"], 0.5)
        self.assertEqual((d["model"], d["tier_cap"]), ("opus", "frontier"))
        out, reqs, _ = self.jev_route(spec, {"t": 0.7}, pol("cheap"), picks={"t": "opus"})
        self.assertEqual(len(reqs), 1)
        # Both capped sets are opus only (below 0.50 by the zero-candidate guard), so one capped question.
        self.assertEqual(sorted(reqs[0]["body"]["questions"]), ["capped_low_t", "route_t", "stakes_t"])
        self.assertEqual(list(reqs[0]["body"]["questions"]["capped_low_t"]["criteria"]), ["opus"])
        self.assertEqual(out["t"]["model"], "opus")

    def test_zero_candidate_guard_heuristic(self):
        spec = {"tasks": {"t": {"candidates": ["opus", "gpt-6.1-sol"], "verifiable_by_code": "FULLY"}}}
        d = fo_route.route(spec, roster(), {"backend": "off"}, policy=pol("cheap"))["t"]
        self.assertIn(d["model"], ("opus", "gpt-6.1-sol"))
        self.assertIn("tier cap mid of profile cheap left no candidate, so the lowest-tier candidates were kept",
                      d["why"])
        self.assertEqual(d["decision"], "act")

    def test_zero_candidate_guard_jev(self):
        spec = {"tasks": {"t": {"candidates": ["fable", "opus", "gpt-6.1-sol"]}}}
        out, reqs, warnings = self.jev_route(spec, {"t": 0.2}, pol("cheap"))
        self.assertEqual(len(reqs), 1)
        # The two capped sets are the same here (opus and sol), so the request asks it once.
        self.assertEqual(sorted(reqs[0]["body"]["questions"]), ["capped_low_t", "route_t", "stakes_t"])
        self.assertEqual(list(reqs[0]["body"]["questions"]["capped_low_t"]["criteria"]), ["opus", "gpt-6.1-sol"])
        self.assertIn(out["t"]["model"], ("opus", "gpt-6.1-sol"))
        self.assertIn("left no candidate, so the lowest-tier candidates were kept", out["t"]["why"])
        self.assertEqual(warnings, ["capped: t: candidate fable is tier top, above the cap mid of profile cheap"])

    def test_guard_never_readds_a_dropped_candidate(self):
        spec = {"tasks": {"t": {"candidates": ["opus", "gpt-6.1-terra"], "needs_independence": "YES",
                                "producer_vendor": "codex", "verifiable_by_code": "FULLY"}}}
        d = fo_route.route(spec, roster(), {"backend": "off"}, policy=pol("cheap"))["t"]
        self.assertEqual((d["model"], d["tied_with"]), ("opus", []))
        out, reqs, _ = self.jev_route(spec, {"t": 0.2}, pol("cheap"))
        for r in reqs:  # task_attributes carry the raw candidate list; the options never hold it
            for q in r["body"]["questions"].values():
                if q["type"] == "choice":
                    self.assertNotIn("gpt-6.1-terra", q["criteria"])
            self.assertNotIn("gpt-6.1-terra", r["body"]["state"]["models"])
        self.assertEqual(out["t"]["model"], "opus")
        kept, removed, guard = fo_policy.cap_candidates(["opus"], roster().tier, 2)
        self.assertEqual((kept, removed, guard), (["opus"], [], True))

    def test_independence_rule_under_every_profile(self):
        spec = {"tasks": {"t": {"candidates": ["opus", "sonnet", "mystery-model", "gpt-6.1-terra"],
                                "needs_independence": "YES", "producer_vendor": "claude"}}}
        none_left = {"tasks": {"t": {"candidates": ["opus", "sonnet"], "needs_independence": "YES",
                                     "producer_vendor": "claude"}}}
        for name in fo_policy.PROFILES_ORDER:
            with self.subTest(profile=name):
                d = fo_route.route(spec, roster(), {"backend": "off"}, policy=pol(name))["t"]
                self.assertEqual(d["model"], "gpt-6.1-terra")
                out, reqs, _ = self.jev_route(spec, {"t": 0.9}, pol(name), picks={"t": "opus"})
                self.assertEqual(out["t"]["decision"], "REJECT")
                options = [list(q["criteria"]) for r in reqs for q in r["body"]["questions"].values()
                           if q["type"] == "choice"]
                self.assertEqual(options, [["gpt-6.1-terra"]])
                with self.assertRaises(fo_route.RouteError) as cm:
                    fo_route.route(none_left, roster(), {"backend": "off"}, policy=pol(name))
                self.assertIn("independence rule", str(cm.exception))

    def test_reject_for_pick_outside_capped_candidates(self):
        spec = {"tasks": {"t": {"candidates": ["opus", "sonnet"]}}}
        out, reqs, _ = self.jev_route(spec, {"t": 0.3}, pol("cheap"), picks={"t": "opus"})
        d = out["t"]
        self.assertEqual((d["decision"], d["review"], d["effort"], d["reviewers"]), ("REJECT", None, None, None))
        self.assertEqual(d["why"], "the judge picked opus, which is not an allowed candidate "
                                   "(the tier cap of profile cheap removed it)")
        with Isolated() as iso, Server(judge({"t": 0.3}, {"t": "opus"})) as srv:
            with open(os.path.join(iso.home, "spec.json"), "w", encoding="utf-8") as f:
                json.dump(spec, f)
            env = {"FO_JEV_BACKEND": "custom", "FO_JEV_BASE_URL": srv.url, "FO_JEV_MODEL": "jev-test"}
            p = run_fo(iso.home, "route", "spec.json", "--profile", "cheap", env_extra=env)
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertIn("tier cap of profile cheap removed it", p.stdout)

    def test_reject_for_pick_outside_candidates_every_profile(self):
        spec = {"tasks": {"t": {"candidates": ["sonnet", "haiku"]}}}
        for name in fo_policy.PROFILES_ORDER:
            with self.subTest(profile=name):
                out, _, _ = self.jev_route(spec, {"t": 0.9}, pol(name), picks={"t": "gpt-6.1-sol"})
                self.assertEqual(out["t"]["decision"], "REJECT")
                self.assertEqual(out["t"]["why"], "the judge picked gpt-6.1-sol, which is not an allowed candidate")

    def test_escalate_high_stakes_near_tie_every_profile(self):
        spec = {"tasks": {"t": {"candidates": ["fable", "opus", "sonnet"]}}}
        for name in fo_policy.PROFILES_ORDER:
            with self.subTest(profile=name):
                out, _, _ = self.jev_route(spec, {"t": 0.9}, pol(name), confidence=0.5)
                self.assertEqual(out["t"]["decision"], "ESCALATE")

    def test_capped_questions_only_when_a_cap_can_bind(self):
        spec = {"tasks": {"a": {"candidates": ["opus", "sonnet"]}, "b": {"candidates": ["haiku", "sonnet"]}}}
        _, reqs, _ = self.jev_route(spec, {"a": 0.3, "b": 0.3}, pol("cheap"))
        _, plain, _ = self.jev_route(spec, {"a": 0.3, "b": 0.3}, None)
        self.assertEqual(len(reqs), 1)
        # Ruling R5'': one request. It asks the questions of today plus the choice over a capped
        # set, only where a cap removes a candidate (a, stakes below 0.50: sonnet only).
        self.assertEqual(sorted(reqs[0]["body"]["questions"]),
                         ["capped_low_a", "route_a", "route_b", "stakes_a", "stakes_b"])
        self.assertEqual(list(reqs[0]["body"]["questions"]["capped_low_a"]["criteria"]), ["sonnet"])
        self.assertEqual(reqs[0]["body"]["state"], plain[0]["body"]["state"])
        mid_only = {"tasks": {"b": {"candidates": ["haiku", "sonnet"]}}}
        _, reqs, _ = self.jev_route(mid_only, {"b": 0.3}, pol("cheap"))
        self.assertEqual(sorted(reqs[0]["body"]["questions"]), ["route_b", "stakes_b"])
        _, reqs, _ = self.jev_route(spec, {"a": 0.3, "b": 0.3}, pol("frontier"))
        self.assertEqual(reqs[0]["body"], plain[0]["body"])

    def test_effort_cap(self):
        spec = {"tasks": {"t": {"candidates": ["opus", "gpt-6.1-sol"]}}}
        want = {("cheap", 0.6): "medium", ("cheap", 0.85): "high", ("fast", 0.6): "low",
                ("fast", 0.85): "medium", ("frontier", 0.6): "high", ("frontier", 0.85): "high",
                ("fast", 0.3): "low"}
        for (name, stakes), effort in want.items():
            with self.subTest(profile=name, stakes=stakes):
                out, _, _ = self.jev_route(spec, {"t": stakes}, pol(name))
                self.assertEqual(out["t"]["effort"], effort)
        self.assertIsNone(fo_policy.cap_effort(None, 0.9, pol("cheap")))

    def test_reviewers_count(self):
        spec = {"tasks": {"t": {"candidates": ["opus", "gpt-6.1-sol"]}}}
        for stakes, n in ((0.6, 1), (0.85, 2)):
            out, _, _ = self.jev_route(spec, {"t": stakes}, pol("cheap"))
            self.assertEqual((out["t"]["review"], out["t"]["reviewers"]), ("two", n))
        self.assertEqual(fo_policy.reviewers_for("one", 0.3, pol("cheap")), 1)
        self.assertEqual(fo_policy.reviewers_for("tests", 0.3, pol("cheap")), 0)
        self.assertIsNone(fo_policy.reviewers_for(None, 0.3, pol("cheap")))
        self.assertEqual(fo_policy.reviewers_for("two", 0.6, pol("fast")), 2)


# ---------- T4 and T5 round cap in the ledger ----------

class LedgerBase(unittest.TestCase):
    def fo(self, home, *args, env=None):
        return run_fo(home, "lessons", *args, env_extra=env)

    def new_run(self, home, run=RUN, env=None):
        p = self.fo(home, "run-new", "--id", run, "--project", "demo", "--artefact", "code", "--title", "t", env=env)
        self.assertEqual(p.returncode, 0, p.stderr)

    def round(self, home, n, *extra, run=RUN, reviewer="codex", env=None, ok=True):
        cause = "first_review" if n == 1 else "fix_regression"
        p = self.fo(home, "run-round", run, "--round", str(n), "--reviewer", reviewer, "--verdict",
                    "request_changes", "--cause", cause, *extra, env=env)
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def note(self, home, run=RUN):
        return os.path.join(home, ".local", "share", "frontier-orchestration", "ledger", "runs", f"fo-run-{run}.md")

    def log(self, home):
        return os.path.join(home, ".local", "share", "frontier-orchestration", "ledger", "log.md")

    def notes_of(self, home, run=RUN):
        """The Note cell of each row of the Rounds table."""
        sec = re.search(r"(?ms)^## Rounds\n(.*?)(?=^## |\Z)", read_text(self.note(home, run))).group(1)
        rows = [line for line in sec.splitlines() if line.startswith("| ") and not line.startswith("| Round")]
        return [fo_lessons.split_cells(line)[-1] for line in rows]


class RunRoundCap(LedgerBase):
    def test_run_round_above_cap_refused(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 7):
                self.round(iso.home, n)
            before, log_before = read_text(self.note(iso.home)), read_text(self.log(iso.home))
            p = self.round(iso.home, 7, ok=False)
            self.assertEqual(p.returncode, 1)
            self.assertTrue(p.stderr.startswith("STOP: round 7 is above the round cap 6 (profile frontier)."), p.stderr)
            for choice in ("ship with the residue listed in the run note",
                           "replace the mechanism instead of patching it", "ask the owner", "--over-cap"):
                self.assertIn(choice, p.stderr)
            self.assertIn("Nothing was written.", p.stderr)
            self.assertEqual(read_text(self.note(iso.home)), before)
            self.assertEqual(read_text(self.log(iso.home)), log_before)

    def test_run_round_over_cap_records_reason(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 7):
                self.round(iso.home, n)
            p = self.round(iso.home, 7, "--over-cap", "the owner asked | once more")
            self.assertIn("over cap: round 7 is above the round cap 6 (profile frontier)", p.stdout)
            self.round(iso.home, 7, "--over-cap", "a second reviewer", "--note", "short", reviewer="gemini")
            notes = self.notes_of(iso.home)
            self.assertEqual(notes[-2:], ["[fo:over-cap] the owner asked / once more",
                                          "[fo:over-cap] a second reviewer; short"])
            self.assertIn("Over cap: yes", read_text(self.log(iso.home)))

    def test_over_cap_needs_reason(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            p = self.round(iso.home, 7, "--over-cap", "   ", ok=False)
            self.assertEqual(p.returncode, 1)
            self.assertIn("--over-cap needs a value", p.stderr)

    def test_over_cap_refused_within_cap(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            p = self.round(iso.home, 1, "--over-cap", "why not", ok=False)
            self.assertEqual(p.returncode, 1)
            self.assertIn("--over-cap is only for a round above the round cap 6", p.stderr)

    def test_replace_over_cap_row_needs_no_reason_again(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 7):
                self.round(iso.home, n)
            self.round(iso.home, 7, "--over-cap", "R")
            p = self.round(iso.home, 7, "--findings", "2", "--replace")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(self.notes_of(iso.home)[-1], "[fo:over-cap] R")
            self.round(iso.home, 7, "--note", "T", "--replace")
            self.assertEqual(self.notes_of(iso.home)[-1], "[fo:over-cap] R; T")

    def test_replace_of_row_without_over_cap_note_is_refused(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 4):
                self.round(iso.home, n)
            path = self.note(iso.home)
            text = read_text(path)
            row = [line for line in text.splitlines() if line.startswith("| 3 |")][0]
            with open(path, "w", encoding="utf-8") as f:
                f.write(text.replace(row, row + "\n" + row.replace("| 3 |", "| 8 |", 1)))
            before = read_text(path)
            # Gate A: 3 fix rounds before round 8, so the cap of cheap (3) applies.
            p = self.round(iso.home, 8, "--replace", env={"FO_PROFILE": "cheap"}, ok=False)
            self.assertEqual(p.returncode, 1)
            self.assertTrue(p.stderr.startswith("STOP: round 8"), p.stderr)
            self.assertEqual(read_text(path), before)

    def test_replace_over_cap_keeps_old_note(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 6):
                self.round(iso.home, n, *(("--note", f"context {n}") if n > 1 else ()))
            cheap = {"FO_PROFILE": "cheap"}
            self.round(iso.home, 5, "--replace", "--over-cap", "owner ok", env=cheap)
            self.assertEqual(self.notes_of(iso.home)[-1], "[fo:over-cap] owner ok; context 5")
            self.round(iso.home, 4, "--replace", "--over-cap", "owner ok", "--note", "new", env=cheap)
            self.assertEqual(self.notes_of(iso.home)[-2], "[fo:over-cap] owner ok; new")

    def test_cap_follows_profile(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            for n in range(1, 4):
                self.round(iso.home, n, env={"FO_PROFILE": "cheap"})
            p = self.round(iso.home, 4, env={"FO_PROFILE": "cheap"}, ok=False)
            self.assertEqual(p.returncode, 1)
            self.assertIn("round cap 3 (profile cheap)", p.stderr)
            self.assertEqual(run_fo(iso.home, "config", "set", "policy.max_rounds", "10").returncode, 0)
            for n in range(4, 8):
                self.round(iso.home, n)

    def test_old_note_above_cap_lints_clean(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            path = self.note(iso.home)
            text = read_text(path)
            rows = "".join(f"| {n} | codex | request_changes | {'first_review' if n == 1 else 'fix_regression'} "
                           f"|  |  |  |  |  | 2026-11-20 |  |\n" for n in range(1, 10))
            head = text.index("|---|", text.index("## Rounds"))
            end = text.index("\n", head) + 1
            with open(path, "w", encoding="utf-8") as f:
                f.write(text[:end] + rows + text[end:])
            p = self.fo(iso.home, "lint")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            d = json.loads(self.fo(iso.home, "rounds", "--json").stdout)
            self.assertEqual((d["rounds"], d["rounds_over_cap"], d["runs_over_cap"]), (9, 3, 1))

    def test_direct_main_has_no_cap(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            root = os.path.join(iso.home, ".local", "share", "frontier-orchestration", "ledger")
            fo_lessons.configure(root, os.path.join(root, "log.md"))
            fo_lessons.configure_policy(None)
            import contextlib
            import io
            with contextlib.redirect_stdout(io.StringIO()) as out:
                for n in range(1, 10):
                    fo_lessons.main(["run-round", RUN, "--round", str(n), "--reviewer", "codex", "--verdict",
                                     "request_changes", "--cause", "first_review" if n == 1 else "fix_regression"])
            self.assertIn(f"{RUN} round 9 request_changes fix_regression", out.getvalue())
            self.assertNotIn("over cap", out.getvalue())


class RoundsOverCap(LedgerBase):
    def make(self, home):
        self.new_run(home)
        for n in range(1, 9):
            self.round(home, n, *(("--over-cap", "a big change") if n > 6 else ()))
        self.new_run(home, "2026-11-21-demo-small")
        for n in (1, 2):
            self.round(home, n, run="2026-11-21-demo-small")

    def test_rounds_over_cap_line_and_json(self):
        with Isolated() as iso:
            self.make(iso.home)
            p = self.fo(iso.home, "rounds")
            self.assertEqual(p.returncode, 0, p.stderr)
            lines = p.stdout.splitlines()
            i = next(n for n, line in enumerate(lines) if line.startswith("rule: "))
            self.assertEqual(lines[i + 1], "over the round cap 6 (profile frontier): 1 run, 2 rounds")
            d = json.loads(self.fo(iso.home, "rounds", "--json").stdout)
            self.assertEqual({k: d[k] for k in ("max_rounds", "profile", "runs_over_cap", "rounds_over_cap")},
                             {"max_rounds": 6, "profile": "frontier", "runs_over_cap": 1, "rounds_over_cap": 2})
            self.assertEqual({r["run"]: r["over_cap"] for r in d["top_runs"]}, {RUN: 2, "2026-11-21-demo-small": 0})
            p = self.fo(iso.home, "rounds", env={"FO_PROFILE": "cheap"})
            self.assertIn("over the round cap 3 (profile cheap): 1 run, 5 rounds", p.stdout)

    def test_rounds_over_cap_respects_since(self):
        with Isolated() as iso:
            self.make(iso.home)
            path = self.note(iso.home)
            text = read_text(path).replace(f"| {time.strftime('%Y-%m-%d')} |", "| 2026-01-02 |")
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            p = self.fo(iso.home, "rounds", "--since", "2026-02-01")
            self.assertIn("over the round cap 6 (profile frontier): 0 runs, 0 rounds", p.stdout)
            p = self.fo(iso.home, "rounds", "--since", "2026-01-01")
            self.assertIn("over the round cap 6 (profile frontier): 1 run, 2 rounds", p.stdout)


# ---------- T6 review ----------

# A fake codex: it records the args of its parent (the fo.py ask child), the prompt it got on
# stdin (per model) and writes an answer to its -o file.
CODEX = r'''#!/bin/sh
echo "$*" >> "$MARKS/ran"
ps -o args= -p "$PPID" >> "$MARKS/ask_args"
[ "$1" = exec ] || exit 0
out=""; m="none"
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2";; -m) m="$2";; esac
  shift
done
cat > "$MARKS/$m.stdin"
echo "REVIEW $m" > "$out"
'''


class ReviewBox:
    def __init__(self, **env):
        self.tmp = tempfile.TemporaryDirectory()
        base = self.tmp.name
        self.home, self.bin, self.marks = (os.path.join(base, n) for n in ("home", "bin", "marks"))
        for p in (self.home, self.bin, self.marks):
            os.makedirs(p)
        path = os.path.join(self.bin, "codex")
        with open(path, "w", encoding="utf-8") as f:
            f.write(CODEX)
        os.chmod(path, stat.S_IRWXU)
        self.env = clean_env(self.home, PATH=f"{self.bin}:/usr/bin:/bin", MARKS=self.marks, FO_JEV_BACKEND="off",
                             **env)

    def run(self, *args, stdin: str = "", env=None) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", FO, "review", *args], capture_output=True, text=True,
                              cwd=self.home, env={**self.env, **(env or {})}, input=stdin, timeout=120)

    def ran(self) -> bool:
        return os.path.exists(os.path.join(self.marks, "ran"))

    def ask_args(self) -> str:
        p = os.path.join(self.marks, "ask_args")
        return read_text(p) if os.path.exists(p) else ""

    def stdin(self, model: str) -> str:
        return read_text(os.path.join(self.marks, f"{model}.stdin"))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.tmp.cleanup()


class ReviewPolicy(unittest.TestCase):
    def test_review_round_above_cap_refused_before_any_child(self):
        with ReviewBox() as box:
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--round", "7")
            self.assertEqual(p.returncode, 1)
            self.assertTrue(p.stderr.startswith("STOP: round 7 is above the round cap 6 (profile frontier)."), p.stderr)
            self.assertNotIn("review refused", p.stderr)
            self.assertFalse(box.ran(), "a reviewer started")
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--round", "4", "--profile", "fast")
            self.assertEqual(p.returncode, 1)
            self.assertIn("round cap 3 (profile fast)", p.stderr)
            self.assertFalse(box.ran())

    def test_review_over_cap_goes_on(self):
        with ReviewBox() as box:
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--round", "7", "--over-cap", "the owner said so")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual([line for line in p.stderr.splitlines() if line.startswith("over cap:")],
                             ["over cap: round 7 is above the round cap 6; going on because: the owner said so"])
            self.assertTrue(box.ran())

    def test_review_last_round_line(self):
        with ReviewBox() as box:
            p = box.run("--reviewers", "codex:gpt-6.1-sol", "--prompt", "x", "--round", "6")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(p.stderr.splitlines(), [fo_policy.last_round_text(6, pol())])
            p = box.run("--reviewers", "codex:gpt-6.1-sol", "--prompt", "x", "--round", "5")
            self.assertEqual(p.stderr, "")

    def test_review_over_cap_rules(self):
        with ReviewBox() as box:
            for argv, msg in ((("--over-cap", "R"), "--over-cap needs --round"),
                              (("--round", "8", "--over-cap", "  "), "--over-cap needs a value"),
                              (("--round", "2", "--over-cap", "R"), "--over-cap is only for a round above the round cap 6"),
                              (("--round", "0"), "--round must be a whole number of 1 or more (at most 9999)"),
                              (("--profile", "gold"), "--profile must be cheap, fast or frontier")):
                with self.subTest(argv=argv):
                    p = box.run("--reviewers", "codex:m1", "--prompt", "x", *argv)
                    self.assertEqual(p.returncode, 1)
                    self.assertEqual(p.stderr.strip(), f"review refused: {msg}")
            self.assertFalse(box.ran())

    def test_review_profile_timeout_default(self):
        with ReviewBox() as box:
            self.assertEqual(box.run("--reviewers", "codex:m1", "--prompt", "x", "--profile", "fast").returncode, 0)
            self.assertIn("--timeout 900", box.ask_args())
        with ReviewBox() as box:
            self.assertEqual(box.run("--reviewers", "codex:m1", "--prompt", "x", "--profile", "fast",
                                     "--timeout", "50").returncode, 0)
            self.assertIn("--timeout 50", box.ask_args())
        with ReviewBox() as box:
            self.assertEqual(box.run("--reviewers", "codex:m1", "--prompt", "x").returncode, 0)
            self.assertIn("--timeout 1800", box.ask_args())

    def test_review_profile_effort_default(self):
        with ReviewBox() as box:
            self.assertEqual(box.run("--reviewers", "codex:m1", "--prompt", "x", "--profile", "cheap").returncode, 0)
            self.assertIn("--effort medium", box.ask_args())
            self.assertIn("model_reasoning_effort=medium", read_text(os.path.join(box.marks, "ran")))
        with ReviewBox() as box:
            self.assertEqual(box.run("--reviewers", "codex:m1", "--prompt", "x").returncode, 0)
            self.assertNotIn("--effort", box.ask_args())
        with ReviewBox() as box:
            self.assertEqual(box.run("--reviewers", "codex:m1", "--prompt", "x", "--profile", "cheap",
                                     "--effort", "high").returncode, 0)
            self.assertIn("--effort high", box.ask_args())
        with ReviewBox() as box:  # the config profile works too
            write_config(box.home, {"policy": {"profile": "fast"}})
            self.assertEqual(box.run("--reviewers", "codex:m1", "--prompt", "x").returncode, 0)
            self.assertIn("--effort low", box.ask_args())

    def test_review_reviewer_advice_line(self):
        with ReviewBox() as box:
            p = box.run("--reviewers", "codex:gpt-6.1-sol,codex:gpt-6-astra", "--prompt", "x", "--profile", "cheap")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(p.stderr.splitlines(),
                             ["profile cheap advises 1 reviewer (2 when stakes >= 0.80); 2 are listed; all 2 run"])
            self.assertEqual(len(box.ask_args().splitlines()), 2, "a listed reviewer was dropped")
            p = box.run("--reviewers", "codex:gpt-6.1-sol,codex:gpt-6-astra", "--prompt", "x")
            self.assertEqual(p.stderr, "")

    def test_labels_block_appended_by_default(self):
        with ReviewBox() as box:
            self.assertEqual(box.run("--reviewers", "codex:m1", "--prompt", "the packet\n").returncode, 0)
            self.assertEqual(box.stdin("m1"), "the packet\n\n" + fo_policy.SEVERITY_BLOCK + "\n\n" + fo_policy.LABELS_BLOCK + "\n")
        with ReviewBox() as box:
            self.assertEqual(box.run("--reviewers", "codex:m1", "--prompt", "the packet", "--labels").returncode, 0)
            self.assertEqual(box.stdin("m1"), "the packet\n\n" + fo_policy.SEVERITY_BLOCK + "\n\n" + fo_policy.LABELS_BLOCK + "\n")

    def test_no_labels_keeps_prompt(self):
        with ReviewBox() as box:
            self.assertEqual(box.run("--reviewers", "codex:m1", "--prompt", "the packet\nline two\n",
                                     "--no-labels").returncode, 0)
            self.assertEqual(box.stdin("m1"), "the packet\nline two\n")

    def test_labels_and_no_labels_refused(self):
        with ReviewBox() as box:
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--labels", "--no-labels")
            self.assertEqual(p.returncode, 1)
            self.assertEqual(p.stderr.strip(), "review refused: --labels and --no-labels cannot both be given")
            self.assertFalse(box.ran())

    def test_labels_block_constant(self):
        block = fo_policy.LABELS_BLOCK
        for word in fo_policy.SEVERITIES + fo_policy.ORIGINS + ("approve", "request_changes", '" | "'):
            self.assertIn(word, block)
        # Ruling R1': the block never holds the two label words in upper case, so every line of it
        # is prose; with no verdict line the verdict is request_changes, so triage adds its backstop.
        self.assertFalse(any(w in block for w in fo_policy.LABEL_WORDS))
        self.assertEqual(fo_policy.parse_answer(block, "x"), ([], [], "request_changes"))
        d = fo_policy.triage([{"file": "a", "reviewer": "x", "read": True, "text": block, "reason": None}], pol())
        self.assertEqual([i["reason"] for i in d["fix_now"]], [fo_policy.BACKSTOP])

    def test_review_run_keyword_cfg_default(self):
        import contextlib
        import io
        with Isolated():
            stats = {}
            with contextlib.redirect_stderr(io.StringIO()) as e:
                self.assertEqual(fo_review.run(["--reviewers", "codex", "--prompt", "x", "--round", "9"], FO, stats), 1)
            self.assertTrue(e.getvalue().startswith("STOP: round 9"), e.getvalue())
            self.assertEqual(stats, {})


# ---------- T7 triage ----------

def answer(*lines) -> str:
    return "\n".join(lines) + "\n"


class Triage(unittest.TestCase):
    def setUp(self):
        self.iso = Isolated()
        self.iso.__enter__()
        self.home = self.iso.home

    def tearDown(self):
        self.iso.__exit__(None, None, None)

    def file(self, name, text):
        path = os.path.join(self.home, name)
        mode = "wb" if isinstance(text, bytes) else "w"
        with open(path, mode, **({} if isinstance(text, bytes) else {"encoding": "utf-8"})) as f:
            f.write(text)
        return path

    def triage(self, *args, env=None):
        p = run_fo(self.home, "triage", *args, "--json", env_extra=env)
        return p, (json.loads(p.stdout) if p.stdout.startswith("{") else None)

    def test_triage_three_lists_in_order(self):
        """Ruling R1.7: pre-existing findings never go to fix now (round 1 put a pre-existing high there)."""
        a = self.file("a.md", answer(
            "FINDING | medium | introduced | src/b.py:3 | a medium one",
            "FINDING | high | pre-existing | src/old.py:9 | an old high",
            "FINDING | blocker | introduced | src/app.py:40 | a blocker",
            "FINDING | high | introduced | src/app.py:12 | a high one",
            "FINDING | low | introduced | src/c.py:1 | a low one",
            "FINDING | medium | pre-existing | src/old.py:2 | an old medium",
            "VERDICT | request_changes"))
        p, d = self.triage(a)
        self.assertEqual(p.returncode, 0, p.stderr)
        loc = lambda items: [(i["severity"], i["origin"], i["file"], i["line"]) for i in items]  # noqa: E731
        self.assertEqual(loc(d["fix_now"]), [("blocker", "introduced", "src/app.py", "40"),
                                             ("high", "introduced", "src/app.py", "12"),
                                             ("medium", "introduced", "src/b.py", "3")])
        self.assertEqual(loc(d["owner_decision"]), [("high", "pre-existing", "src/old.py", "9")])
        self.assertEqual(loc(d["deferred"]), [("low", "introduced", "src/c.py", "1"),
                                              ("medium", "pre-existing", "src/old.py", "2")])
        p, d = self.triage(a, env={"FO_CONFIG": self.file("c.json", json.dumps(
            {"policy": {"fix_order": ["pre-existing", "introduced"]}}))})
        self.assertEqual([i["origin"] for i in d["deferred"]], ["pre-existing", "introduced"])
        self.assertEqual([i["origin"] for i in d["fix_now"]], ["introduced"] * 3)

    def test_triage_merges_same_location(self):
        """Ruling R1.6: only the same file:line AND origin merge (round 1 merged across origins)."""
        a = self.file("rev-a.md", answer("FINDING | medium | introduced | src/app.py:12 | key misses user", "VERDICT | request_changes"))
        b = self.file("rev-b.md", answer("FINDING | high | pre-existing | src/app.py:12 | cache key wrong",
                                         "VERDICT | request_changes"))
        c = self.file("rev-c.md", answer("FINDING | high | introduced | src/app.py:12 | cache key wrong",
                                         "VERDICT | request_changes"))
        p, d = self.triage(a, b, c)
        labelled = [i for i in d["fix_now"] if not i["unlabelled"]]
        self.assertEqual(len(labelled), 1, d)
        item = labelled[0]
        self.assertEqual((item["severity"], item["origin"], item["titles"], item["reviewers"]),
                         ("high", "introduced", ["cache key wrong", "key misses user"], ["rev-a", "rev-c"]))
        self.assertEqual([(i["severity"], i["origin"], i["reviewers"]) for i in d["owner_decision"]],
                         [("high", "pre-existing", ["rev-b"])])
        # rev-b asks for changes and gives only a pre-existing item: the backstop (per file) adds one item.
        self.assertEqual([(i["reviewers"], i["reason"]) for i in d["fix_now"] if i["unlabelled"]],
                         [(["rev-b"], fo_policy.BACKSTOP)])

    def test_triage_floor_by_profile(self):
        a = self.file("a.md", answer("FINDING | medium | introduced | src/app.py:5 | a medium", "VERDICT | request_changes"))
        _, d = self.triage(a)
        self.assertEqual((len(d["fix_now"]), len(d["deferred"]), d["fix_floor"]), (1, 0, "medium"))
        _, d = self.triage(a, "--profile", "cheap")
        self.assertEqual(([i["reason"] for i in d["fix_now"]], len(d["deferred"]), d["fix_floor"]),
                         ([fo_policy.BACKSTOP], 1, "high"))

    def test_triage_preexisting_goes_to_the_owner_or_deferred(self):
        """Ruling R1.7: a pre-existing blocker or high is an owner decision under every floor."""
        a = self.file("a.md", answer("FINDING | medium | pre-existing | src/a.py:1 | old medium",
                                     "FINDING | high | pre-existing | src/a.py:2 | old high",
                                     "FINDING | blocker | pre-existing | src/a.py:3 | old blocker",
                                     "VERDICT | request_changes"))
        for floor in fo_policy.SEVERITIES:
            with self.subTest(floor=floor):
                cfg = self.file("c.json", json.dumps({"policy": {"fix_floor": floor}}))
                _, d = self.triage(a, env={"FO_CONFIG": cfg})
                self.assertEqual([i["reason"] for i in d["fix_now"]], [fo_policy.BACKSTOP])
                self.assertEqual([i["line"] for i in d["owner_decision"]], ["3", "2"])
                self.assertEqual([i["line"] for i in d["deferred"]], ["1"])

    def test_triage_last_round_floor_high(self):
        a = self.file("a.md", answer("FINDING | medium | introduced | src/a.py:1 | m", "VERDICT | request_changes"))
        _, d = self.triage(a, "--round", "5")
        self.assertEqual(len(d["fix_now"]), 1)
        _, d = self.triage(a, "--round", "6")
        self.assertEqual((d["last_round"], d["fix_floor"], [i["reason"] for i in d["fix_now"]], len(d["deferred"])),
                         (True, "high", [fo_policy.BACKSTOP], 1))

    def test_triage_fix_floor_blocker_stays_on_last_round(self):
        a = self.file("a.md", answer("FINDING | high | introduced | src/a.py:1 | h", "VERDICT | request_changes"))
        cfg = self.file("c.json", json.dumps({"policy": {"fix_floor": "blocker"}}))
        _, d = self.triage(a, "--round", "6", env={"FO_CONFIG": cfg})
        self.assertEqual((d["fix_floor"], [i["reason"] for i in d["fix_now"]], len(d["deferred"])),
                         ("blocker", [fo_policy.BACKSTOP], 1))
        self.assertEqual(fo_policy.effective_floor(pol("frontier", fix_floor="low"), 6), "high")

    def test_triage_unparsable_finding_is_unlabelled(self):
        """Ruling R1': every line with FINDING or VERDICT that is not exact is label-like; a file
        gives ONE unlabelled item for all of them, which quotes the first one."""
        a = self.file("a.md", answer(
            "FINDING | major | introduced | src/a.py:1 | bad severity",
            "FINDING | high | new | src/a.py:2 | bad origin",
            "FINDING | high | introduced | src/a.py | no line number",
            "FINDING | high | introduced | src/a.py:4",
            "FINDING | high | introduced | src/a.py:5 |  ",
            "Finding: the cache is wrong",  # prose: no upper case FINDING
            "FINDING | high | introduced | src/a.py:7 | a good one",
            "VERDICT | request_changes"))
        p, d = self.triage(a)
        self.assertEqual([i["reason"] for i in d["fix_now"] if i["unlabelled"]],
                         [fo_policy.LABEL_LIKE.format(n=5)])
        self.assertEqual(d["fix_now"][0]["text"], "FINDING | major | introduced | src/a.py:1 | bad severity")
        self.assertEqual(d["fix_now"][-1]["line"], "7")
        self.assertEqual(d["unlabelled"], 1)
        p = run_fo(self.home, "triage", a)
        self.assertIn("note: 1 unlabelled item is in fix now", p.stdout)
        self.assertIn('1. unlabelled  a: 5 line(s) look like labels but are not exact: read the answer: '
                      '"FINDING | major | introduced', p.stdout)

    def test_triage_request_changes_without_findings_is_unlabelled(self):
        a = self.file("a.md", answer("I do not like it.", "VERDICT | request_changes"))
        _, d = self.triage(a)
        self.assertEqual([i["reason"] for i in d["fix_now"]], [fo_policy.BACKSTOP])
        ok = self.file("b.md", answer("All good.", "VERDICT | approve"))
        _, d = self.triage(ok)
        self.assertEqual((d["fix_now"], d["unlabelled"], d["files"][0]["verdict"]), ([], 0, "approve"))

    def test_triage_missing_verdict_is_request_changes(self):
        a = self.file("a.md", answer("FINDING | low | introduced | src/a.py:1 | nit"))
        _, d = self.triage(a)
        self.assertEqual(d["files"][0]["verdict"], "request_changes")
        self.assertEqual([i["reason"] for i in d["fix_now"]], [fo_policy.BACKSTOP])
        self.assertEqual(len(d["deferred"]), 1)

    def test_triage_bad_verdict_line_is_request_changes(self):
        for bad in ("VERDICT | looks fine", "VERDICT: looks fine", "VERDICT | approve.", "VERDICT | Approve"):
            with self.subTest(line=bad):
                a = self.file("a.md", answer(bad, "VERDICT | approve"))
                _, d = self.triage(a)
                self.assertEqual(d["files"][0]["verdict"], "request_changes")
                self.assertEqual([i["reason"] for i in d["fix_now"]], [fo_policy.LABEL_LIKE.format(n=1)])
        prose = self.file("p.md", answer("Verdict: looks fine", "VERDICT | approve"))  # no upper case word: prose
        _, d = self.triage(prose)
        self.assertEqual((d["files"][0]["verdict"], d["fix_now"]), ("approve", []))
        b = self.file("b.md", answer("FINDING | high | introduced | src/a.py:1 | x", "VERDICT | approve",
                                     "VERDICT | request_changes"))
        _, d = self.triage(b)
        self.assertEqual(d["files"][0]["verdict"], "request_changes")

    def test_triage_markdown_wrappers_fail_closed(self):
        """Ruling R1': a label in Markdown (list marker, backticks, quote) is not exact: it is
        label-like, so the file gives one unlabelled item and its verdict is request_changes."""
        a = self.file("a.md", answer(
            "- FINDING | high | introduced | src/a.py:1 | dash",
            "`FINDING | high | introduced | `src/a.py:2` | ticks`",
            "> FINDING | high | introduced | src/a.py:3 | quote",
            "2. FINDING | high | introduced | src/a.py:4 | numbered",
            "  * VERDICT | Request_Changes  "))
        _, d = self.triage(a)
        self.assertEqual([i["reason"] for i in d["fix_now"]], [fo_policy.LABEL_LIKE.format(n=5)])
        self.assertEqual((d["unlabelled"], d["files"][0]["verdict"]), (1, "request_changes"))

    def test_triage_table_bold_heading_checkbox_fail_closed(self):
        a = self.file("a.md", answer(
            "| FINDING | blocker | introduced | src/app.py:12 | The cache key misses the user id |",
            "**FINDING** | blocker | introduced | src/app.py:20 | Token is logged",
            "### FINDING | high | introduced | src/app.py:30 | Race on write",
            "- [ ] FINDING | high | introduced | src/app.py:31 | box",
            "__FINDING__ | high | introduced | src/app.py:32 | underscores",
            "| **VERDICT** | approve |"))
        p, d = self.triage(a)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([i["reason"] for i in d["fix_now"]], [fo_policy.LABEL_LIKE.format(n=6)])
        self.assertEqual(d["fix_now"][0]["text"],
                         "| FINDING | blocker | introduced | src/app.py:12 | The cache key misses the user id |")
        self.assertEqual((d["unlabelled"], d["files"][0]["verdict"]), (1, "request_changes"))

    def test_triage_lookalikes_are_label_like_and_prose_is_ignored(self):
        """Ruling R1': a line with upper case FINDING that is not exact is label-like (one item);
        a line without the upper case words is prose and is ignored."""
        a = self.file("a.md", answer(
            "FINDING | low | introduced | src/app.py:5 | nit",
            "FINDINGS | blocker | introduced | src/app.py:12 | plural",
            "Also: FINDING | blocker | introduced | src/app.py:13 | not at the start",
            "The finding at line 9 is a nit.",
            "VERDICT | request_changes"))
        p, d = self.triage(a, "--profile", "cheap")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([i["reason"] for i in d["fix_now"]], [fo_policy.LABEL_LIKE.format(n=2)])
        self.assertEqual([i["line"] for i in d["deferred"]], ["5"])
        prose = self.file("b.md", answer("FINDING | low | introduced | src/app.py:5 | nit",
                                         "The finding at line 9 is a nit.", "VERDICT | request_changes"))
        _, d = self.triage(prose, "--profile", "cheap")
        self.assertEqual([i["reason"] for i in d["fix_now"]], [fo_policy.BACKSTOP])

    def test_triage_text_strips_control_characters(self):
        a = self.file("rev\x1b[31m.md", answer(
            "FINDING | high | introduced | src/\x1b[2Ja.py:3 | title \x1b]0;x\x07 here",
            "FINDING | major | introduced | src/a.py:4 | bad \x1b[2J",
            "VERDICT | request_changes"))
        p = run_fo(self.home, "triage", a)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("\x1b", p.stdout)
        self.assertNotIn("\x07", p.stdout)
        self.assertIn("src/?[2Ja.py:3  title ?]0;x? here  [rev?[31m]", p.stdout)
        self.assertIn("unlabelled  rev?[31m: 1 line(s) look like labels but are not exact", p.stdout)
        self.assertIn('"FINDING | major | introduced | src/a.py:4 | bad [2J"', p.stdout)  # quote: control characters removed

    def test_triage_unreadable_file_exit_1(self):
        good = self.file("good.md", answer("FINDING | high | introduced | src/a.py:1 | x", "VERDICT | request_changes"))
        bad = self.file("bad.md", b"\xff\xfe\x00 not utf-8 \xff")
        big = self.file("big.md", b"a" * (16 * 1024 * 1024 + 1))
        p, d = self.triage(good, os.path.join(self.home, "missing.md"), bad, big)
        self.assertEqual(p.returncode, 1)
        self.assertEqual([i["reason"] for i in d["fix_now"] if i["unlabelled"]],
                         ["cannot read: No such file or directory", "cannot read: not UTF-8 text",
                          "cannot read: larger than 16 MB"])
        self.assertNotIn("text", d["fix_now"][0])
        self.assertEqual(d["fix_now"][-1]["line"], "1")
        self.assertFalse(d["all_read"])

    def test_triage_exit_0_when_all_read(self):
        a = self.file("a.md", "﻿" + answer("VERDICT | approve"))
        p, d = self.triage(a)
        self.assertEqual((p.returncode, d["all_read"]), (0, True))
        p = run_fo(self.home, "triage")
        self.assertEqual(p.returncode, 1)
        self.assertIn("usage: fo.py triage", p.stdout)
        files = [self.file(f"f{i}.md", answer("VERDICT | approve")) for i in range(17)]
        p = run_fo(self.home, "triage", *files)
        self.assertEqual((p.returncode, p.stderr.strip()), (1, "triage refused: give 1 to 16 answer files"))

    def test_triage_json_keys(self):
        a = self.file("a.md", answer("FINDING | high | introduced | src/app.py:12 | t", "VERDICT | request_changes"))
        _, d = self.triage(a, "--round", "3", "--profile", "cheap")
        self.assertEqual(list(d), ["profile", "source", "round", "max_rounds", "last_round", "over_cap", "fix_floor",
                                   "fix_order", "files", "fix_now", "owner_decision", "deferred", "unlabelled",
                                   "all_read"])
        self.assertEqual(d["files"], [{"file": a, "reviewer": "a", "read": True, "verdict": "request_changes",
                                       "findings": 1, "unlabelled": 0}])
        self.assertEqual(d["fix_now"], [{"severity": "high", "origin": "introduced", "file": "src/app.py", "line": "12",
                                         "title": "t", "titles": ["t"], "reviewers": ["a"], "unlabelled": False,
                                         "reason": None}])
        self.assertEqual((d["profile"], d["source"], d["round"], d["max_rounds"], d["last_round"], d["over_cap"]),
                         ("cheap", "flag", 3, 3, True, False))

    def test_triage_text(self):
        a = self.file("reviewer-a.md", answer("FINDING | high | introduced | src/app.py:12 | The cache key misses the user id",
                                              "FINDING | medium | introduced | src/app.py:40 | A log line is too long",
                                              "VERDICT | request_changes"))
        b = self.file("reviewer-b.md", answer("FINDING | high | introduced | src/app.py:12 | same",
                                              "FINDING | major | introduced | src/app.py:1 | x",
                                              "VERDICT | request_changes"))
        p = run_fo(self.home, "triage", a, b, "--round", "3", "--profile", "cheap")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.splitlines(), [
            "triage: 2 answer files, round 3 of 3 (last round), profile cheap (flag), fix floor high",
            "fix now (2):",
            '  1. unlabelled  reviewer-b: 1 line(s) look like labels but are not exact: read the answer: '
            '"FINDING | major | introduced | src/app.py:1 | x"',
            "  2. high introduced src/app.py:12  The cache key misses the user id  [reviewer-a, reviewer-b]",
            "       also: same",
            "owner decision (0):",
            "deferred (1):",
            "  1. medium introduced src/app.py:40  A log line is too long  [reviewer-a]",
            "note: 1 unlabelled item is in fix now: read it in the answer file and label it by hand.",
        ])

    def test_triage_over_cap_prints_stop_on_stderr(self):
        a = self.file("a.md", answer("VERDICT | approve"))
        p = run_fo(self.home, "triage", a, "--round", "7")
        self.assertEqual(p.returncode, 0)
        self.assertTrue(p.stderr.startswith("STOP: round 7 is above the round cap 6"), p.stderr)
        self.assertIn("round 7 of 6 (over the cap)", p.stdout)

    def test_triage_no_network(self):
        a = self.file("a.md", answer("VERDICT | approve"))
        with Server(lambda path, body, h: (204, {})) as srv:
            env = {"FO_TELEMETRY_ENDPOINT": srv.url + "/api/e", "FO_TELEMETRY_KEY": "phc_test"}
            self.assertEqual(run_fo(self.home, "telemetry", "on", env_extra=env).returncode, 0)
            for argv in (("triage", a), ("triage", a, "--json"), ("policy",), ("policy", "--json")):
                self.assertEqual(run_fo(self.home, *argv, env_extra=env).returncode, 0)
            time.sleep(1.0)  # a detached sender, if any, has time to arrive
            self.assertEqual(srv.requests, [])
            log = os.path.join(self.home, ".local", "state", "frontier-orchestration", "telemetry-log.jsonl")
            self.assertFalse(os.path.exists(log) and read_text(log).strip(), "an event was recorded")


# ---------- T8 no new telemetry ----------

class NoNewTelemetry(unittest.TestCase):
    def test_policy_and_triage_send_nothing(self):
        with Isolated() as iso:
            path = os.path.join(iso.home, "a.md")
            with open(path, "w", encoding="utf-8") as f:
                f.write("VERDICT | approve\n")
            for argv in (("policy",), ("policy", "--json", "--profile", "cheap"), ("triage", path),
                         ("triage", path, "--json", "--round", "2")):
                p = run_dbg(iso.home, *argv)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(events(p.stderr), [], argv)
        src = read_text(FO)
        for name in ("cmd_policy", "cmd_triage"):
            body = src[src.index(f"def {name}("):]
            body = body[:body.index("\ndef ", 1)]
            self.assertNotIn("record(", body)
        self.assertNotIn("record(", read_text(os.path.join(SKILL, "scripts", "fo_policy.py")))

    def test_route_profile_event_has_same_keys(self):
        with Isolated() as iso:
            plain = events(run_dbg(iso.home, "route", "--demo").stderr)
            cheap = events(run_dbg(iso.home, "route", "--demo", "--profile", "cheap").stderr)
            self.assertEqual([e["event"] for e in plain], ["fo_route"])
            self.assertEqual([e["event"] for e in cheap], ["fo_route"])
            self.assertEqual(set(content(plain[0]["properties"])), set(content(cheap[0]["properties"])))
            p = run_dbg(iso.home, "route", "--demo", "--profile", "gold")
            self.assertEqual((p.returncode, events(p.stderr)), (1, []))

    def test_review_cap_refusal_sends_nothing(self):
        with Isolated() as iso:
            p = run_dbg(iso.home, "review", "--reviewers", "codex", "--prompt", "x", "--round", "7")
            self.assertEqual(p.returncode, 1)
            self.assertEqual(events(p.stderr), [])
            p = run_dbg(iso.home, "review", "--reviewers", "codex", "--prompt", "x", "--labels", "--no-labels")
            self.assertEqual(events(p.stderr), [])

    def test_run_round_cap_refusal_sends_nothing(self):
        with Isolated() as iso:
            self.assertEqual(run_dbg(iso.home, "lessons", "run-new", "--id", RUN, "--project", "demo", "--artefact",
                                     "code", "--title", "t").returncode, 0)
            for n in range(1, 7):  # Gate A: the cap counts fix rounds, so record 6 of them first
                self.assertEqual(run_dbg(iso.home, "lessons", "run-round", RUN, "--round", str(n), "--reviewer",
                                         "codex", "--verdict", "request_changes", "--cause",
                                         "first_review" if n == 1 else "fix_regression").returncode, 0)
            for argv in (("--round", "7"), ("--round", "2", "--over-cap", "R"), ("--round", "7", "--over-cap", " ")):
                p = run_dbg(iso.home, "lessons", "run-round", RUN, *argv, "--reviewer", "codex",
                            "--verdict", "approve", "--cause", "fix_regression")
                self.assertEqual(p.returncode, 1, argv)
                self.assertEqual(events(p.stderr), [], argv)

    def test_run_round_over_cap_event_equals_plain(self):
        with Isolated() as iso:
            run_dbg(iso.home, "lessons", "run-new", "--id", RUN, "--project", "demo", "--artefact", "code", "--title", "t")
            plain = run_dbg(iso.home, "lessons", "run-round", RUN, "--round", "1", "--reviewer", "codex",
                            "--verdict", "request_changes", "--cause", "first_review")
            for n in range(2, 7):  # Gate A: the cap counts fix rounds, so record 6 of them first
                run_dbg(iso.home, "lessons", "run-round", RUN, "--round", str(n), "--reviewer", "codex",
                        "--verdict", "request_changes", "--cause", "fix_regression")
            over = run_dbg(iso.home, "lessons", "run-round", RUN, "--round", "7", "--reviewer", "codex",
                           "--verdict", "request_changes", "--cause", "fix_regression", "--over-cap", "R")
            self.assertEqual(over.returncode, 0, over.stderr)
            a, b = events(plain.stderr), events(over.stderr)
            self.assertEqual([e["event"] for e in a], ["fo_lessons"])
            self.assertEqual([e["event"] for e in b], ["fo_lessons"])
            self.assertEqual(content(a[0]["properties"]), content(b[0]["properties"]))

    def test_setup_policy_flags_do_not_change_setup_props(self):
        with Isolated():
            cfg = fo_config.load()
            resolved = {v: {"enabled": True, "via": "cli"} for v in fo_config.VENDORS}
            with_policy = fo_config.deep_merge(cfg, {"policy": {"profile": "cheap", "max_rounds": 4}})
            self.assertEqual(fo_telemetry.setup_props(cfg, resolved), fo_telemetry.setup_props(with_policy, resolved))
        with Isolated() as iso, Server(lambda p, b, h: (204, {})) as srv:
            env = {"FO_TELEMETRY_ENDPOINT": srv.url + "/api/e", "FO_TELEMETRY_KEY": "phc_test"}
            base = ("setup", "--non-interactive", "--jev", "off", "--providers", "claude,codex", "--telemetry", "yes")
            self.assertEqual(run_fo(iso.home, *base, env_extra=env).returncode, 0)
            # The first setup's event must be audited, sent and marked as accepted (the sender runs
            # detached): wait for the mark, so the test never passes on zero events or races it.
            mark = os.path.join(fo_config.state_dir(), fo_telemetry.SETUP_STATE)
            deadline = time.monotonic() + 30
            while not os.path.exists(mark) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(os.path.exists(mark), "the first setup event was never accepted")
            n = len(fo_telemetry.read_log())
            self.assertGreaterEqual(n, 1)
            self.assertEqual([r["path"] for r in srv.requests].count("/api/e"), 1)
            p = run_fo(iso.home, "setup", "--non-interactive", "--profile", "cheap", "--max-rounds", "4", env_extra=env)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(len(fo_telemetry.read_log()), n, "a setup that changes only the policy sent an event")

    def test_doctor_event_unchanged(self):
        with Isolated() as iso:
            p = run_dbg(iso.home, "doctor", env={"FO_PROFILE": "cheap"})
            evs = events(p.stderr)
            self.assertEqual([e["event"] for e in evs], ["fo_doctor"])
            self.assertEqual(set(content(evs[0]["properties"])) - {"fo_version", "host"}, {"ok"})

    def test_telemetry_files_unchanged(self):
        for rel, digest in BASE_SHA256.items():
            with self.subTest(path=rel):
                with open(os.path.join(ROOT, rel), "rb") as f:
                    self.assertEqual(hashlib.sha256(f.read()).hexdigest(), digest)
        for name in ("fo_policy.py", "fo_review.py", "fo_route.py", "fo_lessons.py", "fo_config.py"):
            self.assertNotIn("import fo_telemetry", read_text(os.path.join(SKILL, "scripts", name)), name)


# ---------- T10 setup, installer, doctor ----------

class SetupSurface(unittest.TestCase):
    BASE = ("setup", "--non-interactive", "--jev", "off", "--providers", "claude,codex", "--telemetry", "no")

    def test_setup_policy_flags_written(self):
        with Isolated() as iso:
            p = run_fo(iso.home, *self.BASE, "--profile", "cheap", "--max-rounds", "4", "--fix-floor", "blocker")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            cfg = read_json(os.path.join(iso.home, CONFIG))
            self.assertEqual(cfg["policy"], {"profile": "cheap", "max_rounds": 4, "fix_floor": "blocker"})
            self.assertIn("policy: profile cheap (flag), max rounds 4 (config), fix floor blocker (config)",
                          p.stdout.splitlines())
            p = run_fo(iso.home, "setup", "--non-interactive", "--max-rounds", "default", "--fix-floor", "default")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("policy: profile cheap (config), max rounds 3 (profile default), "
                          "fix floor high (profile default)", p.stdout.splitlines())
        with Isolated() as iso:
            p = run_fo(iso.home, *self.BASE)
            self.assertIn("policy: profile frontier (default), max rounds 6 (profile default), "
                          "fix floor medium (profile default)", p.stdout.splitlines())
            self.assertNotIn("policy", read_json(os.path.join(iso.home, CONFIG)))

    def test_setup_policy_flags_do_not_cause_exit_3(self):
        with Isolated() as iso:
            p = run_fo(iso.home, "setup", "--non-interactive", "--providers", "claude", "--telemetry", "no",
                       "--profile", "cheap")
            self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
            self.assertEqual(json.loads(p.stdout.splitlines()[-1]), {"needs": ["--jev"]})
            self.assertFalse(os.path.exists(os.path.join(iso.home, CONFIG)))
            self.assertNotIn("--profile:", p.stdout)
            self.assertNotIn("review profile", p.stdout)

    def test_setup_bad_policy_flag_refused(self):
        with Isolated() as iso:
            self.assertEqual(run_fo(iso.home, *self.BASE).returncode, 0)
            before = read_text(os.path.join(iso.home, CONFIG))
            for argv, msg in ((("--profile", "gold"), "--profile must be cheap, fast or frontier"),
                              (("--max-rounds", "0"), "--max-rounds must be a whole number from 1 to 50, or default"),
                              (("--max-rounds", "51"), "--max-rounds must be a whole number from 1 to 50, or default"),
                              (("--fix-floor", "top"), "--fix-floor must be blocker, high, medium or low, or default")):
                with self.subTest(argv=argv):
                    p = run_fo(iso.home, *self.BASE, *argv)
                    self.assertEqual(p.returncode, 1)
                    self.assertIn(msg, p.stderr)
                    self.assertEqual(read_text(os.path.join(iso.home, CONFIG)), before)

    def install(self, home, answers, extra_env=None):
        env = clean_env(home, PATH=os.path.join(home, "bin") + ":/usr/bin:/bin", FO_TUI="plain", **(extra_env or {}))
        return subprocess.run([sys.executable, "-I", FO, "install"], input="\n".join(answers) + "\n",
                              capture_output=True, text=True, env=env, timeout=60, cwd=home)

    def test_installer_profile_select(self):
        with Isolated() as iso:
            b = os.path.join(iso.home, "bin")
            os.makedirs(b)
            path = os.path.join(b, "claude")
            with open(path, "w", encoding="utf-8") as f:
                f.write('#!/bin/sh\ncase "$1" in auth) echo \'{"loggedIn": true}\';; esac\n')
            os.chmod(path, stat.S_IRWXU)
            # engine 4 = none; provider 1 = Claude; telemetry 2 = no; profile 3 = cheap; ledger default
            p = self.install(iso.home, ["4", "1", "2", "3", ""])
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("Which review profile should this skill use?", p.stdout)
            for hint in ("any model tier, 2 reviewers, up to 6 rounds (default)",
                         "low effort, shorter reviewer timeout, up to 3 rounds",
                         "mid tier for low stakes, 1 reviewer below 0.80 stakes, up to 3 rounds"):
                self.assertIn(hint, p.stdout)
            self.assertEqual(read_json(os.path.join(iso.home, CONFIG))["policy"], {"profile": "cheap"})
            self.assertIn("Profile: cheap", p.stdout)
            self.assertIn("choose 1-3 [3]: ", self.install(iso.home, ["4", "1", "2", "", ""]).stdout)
            self.assertEqual(read_json(os.path.join(iso.home, CONFIG))["policy"], {"profile": "cheap"})
            p = self.install(iso.home, ["4", "1", "2", "", ""], {"FO_PROFILE": "fast"})
            self.assertIn("FO_PROFILE is set in this shell and overrides the profile you choose here.", p.stdout)

    def test_doctor_policy_line(self):
        with Isolated() as iso:
            p = run_fo(iso.home, "doctor", env_extra={"FO_JEV_BACKEND": "off"})
            self.assertIn("ok   policy profile frontier (default): max rounds 6, fix floor medium, "
                          "review timeout 1800 s", p.stdout.splitlines())
            p = run_fo(iso.home, "doctor", env_extra={"FO_JEV_BACKEND": "off", "FO_PROFILE": "fast"})
            self.assertIn("ok   policy profile fast (env): max rounds 3, fix floor high, review timeout 900 s",
                          p.stdout.splitlines())


if __name__ == "__main__":
    unittest.main()
