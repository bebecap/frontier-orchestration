"""The review tier and the effort hint that every route decision carries.

The tier table is checked on both judge paths: the local heuristic (backend off) and a Jev server
(a real local HTTP server). The old decision fields must not change, so the demo route on backend
off is compared with a snapshot taken before the new fields existed.
"""

from __future__ import annotations

import unittest

from helpers import Isolated, Server, run_fo

import fo_config
import fo_route

# The demo route on backend off, before the review and effort fields were added.
DEMO_OFF_SNAPSHOT = {
    "repo_sweep": {"model": "sonnet", "confidence": None, "stakes": 0.4, "decision": "act",
                   "why": "no confidence (heuristic) but stakes 0.40 are low; the choice barely matters",
                   "judge": "heuristic", "tied_with": []},
    "estimate_review": {"model": "gpt-6-astra", "confidence": None, "stakes": 0.85, "decision": "ESCALATE",
                        "why": "heuristic route AND stakes 0.85 at or above 0.5", "judge": "heuristic",
                        "tied_with": ["gpt-6.1-sol", "gpt-5.6-sol", "gemini-4-argon"]},
    "arithmetic_audit": {"model": "haiku", "confidence": None, "stakes": 0.1, "decision": "act",
                         "why": "no confidence (heuristic) but stakes 0.10 are low; the choice barely matters",
                         "judge": "heuristic", "tied_with": []},
}

# The text of `render` for the snapshot above, before the new lines were added.
DEMO_OFF_TABLE = """\
task              model               conf  stakes  decision
--------------------------------------------------------------
repo_sweep        sonnet               -      0.40  act
estimate_review   gpt-6-astra          -      0.85  ESCALATE
arithmetic_audit  haiku                -      0.10  act

  repo_sweep: no confidence (heuristic) but stakes 0.40 are low; the choice barely matters
  estimate_review: heuristic route AND stakes 0.85 at or above 0.5 (tied with gpt-6.1-sol, gpt-5.6-sol, gemini-4-argon)
  arithmetic_audit: no confidence (heuristic) but stakes 0.10 are low; the choice barely matters

Judge: local heuristic (jev.backend = off). No calibrated confidence; stakes are rule-based.

ESCALATED: estimate_review
Break the tie with HEAD-TO-HEAD Nouls over the same candidates, or run both and reconcile."""

OLD_FIELDS = ("model", "confidence", "stakes", "stakes_exact", "decision", "why", "judge", "tied_with")


def roster():
    with Isolated():
        return fo_route.Roster(fo_config.roster())


def per_task_judge(stakes: dict, picks: dict | None = None, confidence: float = 0.95):
    """A System One server that answers stakes[task] for each stakes_ question and picks
    picks[task] (or the first option) for each route_ question."""
    picks = picks or {}

    def reply(path, body, headers):
        if path != "/v1/systemone":
            return 404, {"detail": "not found"}
        answers = {}
        for qid, q in body["questions"].items():
            if q["type"] == "noul":
                answers[qid] = {"noul": stakes[qid[len("stakes_"):]]}
            else:
                tid = qid[len("route_"):]
                answers[qid] = {"choice": picks.get(tid, next(iter(q["criteria"]))), "confidence": confidence}
        return 200, {"model": body.get("model"), "answers": answers}

    return reply


def jev_settings(url: str) -> dict:
    return {"backend": "custom", "base_url": url, "model": "jev-latest", "key_required": False, "timeout_s": 10}


class ReviewTierFunction(unittest.TestCase):
    def test_table(self):
        floor = fo_route.STAKES_FLOOR
        cases = [
            (0.1, {"verifiable_by_code": "FULLY"}, "tests"),
            (0.1, {"verifiable_by_code": "fully, with a unit test"}, "tests"),
            (0.1, {"verifiable_by_code": "partly"}, "one"),
            (0.1, {"verifiable_by_code": "no"}, "one"),
            (0.1, {}, "one"),
            (0.1, {"verifiable_by_code": "not fully"}, "one"),
            (floor, {"verifiable_by_code": "FULLY"}, "two"),
            (floor, {"verifiable_by_code": "no"}, "two"),
            (0.99, {"verifiable_by_code": "fully"}, "two"),
        ]
        for stakes, attrs, want in cases:
            with self.subTest(stakes=stakes, attrs=attrs):
                self.assertEqual(fo_route.review_tier(stakes, attrs), want)

    def test_boundary_uses_the_exact_stakes(self):
        just_below = fo_route.STAKES_FLOOR - 1e-9
        self.assertEqual(fo_route.review_tier(just_below, {"verifiable_by_code": "FULLY"}), "tests")
        self.assertEqual(fo_route.review_tier(fo_route.STAKES_FLOOR, {"verifiable_by_code": "FULLY"}), "two")
        self.assertEqual(fo_route.effort_hint(just_below, {}), "low")
        self.assertEqual(fo_route.effort_hint(fo_route.STAKES_FLOOR, {}), "high")


class EffortHint(unittest.TestCase):
    def test_plain_hint(self):
        self.assertEqual(fo_route.effort_hint(0.2, None), "low")
        self.assertEqual(fo_route.effort_hint(0.8, None), "high")

    def test_roster_entry_does_not_clamp(self):
        """The roster has no field that lists effort levels, so a roster entry cannot change the hint."""
        entry = {"vendor": "gemini", "tier": "frontier", "description": "effort up to xhigh",
                 "efforts": ["xhigh"], "effort_levels": ["medium"]}
        self.assertEqual(fo_route.effort_hint(0.2, entry), "low")
        self.assertEqual(fo_route.effort_hint(0.8, entry), "high")
        for mid in roster().models:
            with self.subTest(model=mid):
                self.assertEqual(fo_route.effort_hint(0.8, roster().entry(mid)), "high")

    def test_roster_entry_accessor(self):
        r = roster()
        self.assertEqual(r.entry("sol"), r.models["gpt-6.1-sol"])
        self.assertEqual(r.entry("not-a-model"), {})


class HeuristicPath(unittest.TestCase):
    def test_tier_table(self):
        spec = {"tasks": {
            "fmt": {"verifiable_by_code": "FULLY", "candidates": ["haiku", "sonnet"]},     # stakes 0.20
            "sweep": {"verifiable_by_code": "partly", "candidates": ["haiku", "sonnet"]},  # stakes 0.50
            "cheap": {"verifiable_by_code": "partly", "cost_sensitivity": "high",
                      "candidates": ["haiku", "sonnet"]},                                   # stakes 0.40
            "review": {"needs_independence": "YES", "producer_vendor": "claude", "verifiable_by_code": "no",
                       "candidates": ["gpt-6-astra", "gemini-4-argon"]},                     # stakes 0.90
        }}
        out = fo_route.route(spec, roster(), {"backend": "off"})
        got = {t: (d["stakes"], d["review"], d["effort"]) for t, d in out.items()}
        self.assertEqual(got, {"fmt": (0.2, "tests", "low"), "sweep": (0.5, "two", "high"),
                               "cheap": (0.4, "one", "low"), "review": (0.9, "two", "high")})
        self.assertEqual(out["review"]["decision"], "ESCALATE")

    def test_old_fields_match_the_snapshot(self):
        out = fo_route.route(fo_route.DEMO, roster(), {"backend": "off"})
        self.assertEqual({t: {k: v for k, v in d.items() if k not in ("review", "effort")} for t, d in out.items()},
                         DEMO_OFF_SNAPSHOT)
        self.assertEqual({t: (d["review"], d["effort"]) for t, d in out.items()},
                         {"repo_sweep": ("one", "low"), "estimate_review": ("two", "high"),
                          "arithmetic_audit": ("tests", "low")})


class JevPath(unittest.TestCase):
    SPEC = {"tasks": {
        "fmt": {"verifiable_by_code": "FULLY", "candidates": ["haiku", "sonnet"]},
        "sweep": {"verifiable_by_code": "partly", "candidates": ["haiku", "sonnet"]},
        "edge": {"verifiable_by_code": "FULLY", "candidates": ["haiku", "sonnet"]},
        "gate": {"verifiable_by_code": "fully", "candidates": ["opus", "sonnet"]},
        "esc": {"verifiable_by_code": "no", "candidates": ["opus", "sonnet"]},
    }}
    STAKES = {"fmt": 0.2, "sweep": 0.3, "edge": 0.4999, "gate": 0.5, "esc": 0.9}

    def run_route(self, picks=None, confidence=0.95):
        with Isolated(), Server(per_task_judge(self.STAKES, picks, confidence)) as srv:
            return fo_route.route(self.SPEC, roster(), jev_settings(srv.url))

    def test_tier_table(self):
        out = self.run_route()
        got = {t: (d["review"], d["effort"]) for t, d in out.items()}
        self.assertEqual(got, {"fmt": ("tests", "low"), "sweep": ("one", "low"), "edge": ("tests", "low"),
                               "gate": ("two", "high"), "esc": ("two", "high")})

    def test_escalate_has_a_tier(self):
        out = self.run_route(confidence=0.5)
        self.assertEqual(out["esc"]["decision"], "ESCALATE")
        self.assertEqual((out["esc"]["review"], out["esc"]["effort"]), ("two", "high"))

    def test_rounded_stakes_do_not_move_the_tier(self):
        """0.4999 rounds to 0.5 in the output, but the gate and the tier use the exact value."""
        d = self.run_route()["edge"]
        self.assertEqual(d["stakes"], 0.5)
        self.assertEqual(d["stakes_exact"], 0.4999)
        self.assertEqual((d["decision"], d["review"], d["effort"]), ("act", "tests", "low"))

    def test_reject_gives_null(self):
        out = self.run_route(picks={"fmt": "opus"})
        self.assertEqual(out["fmt"]["decision"], "REJECT")
        self.assertIsNone(out["fmt"]["review"])
        self.assertIsNone(out["fmt"]["effort"])
        self.assertIn("next step per task:\n  fmt: review -, effort -", fo_route.render(out))

    def test_old_fields_unchanged(self):
        """Without the new fields, each decision has exactly the keys and values it had before."""
        out = self.run_route()
        for tid, d in out.items():
            with self.subTest(task=tid):
                self.assertEqual(set(d) - {"review", "effort"}, set(OLD_FIELDS) - {"tied_with"})
                stakes = self.STAKES[tid]
                self.assertEqual(d["stakes_exact"], stakes)
                self.assertEqual(d["decision"], fo_route.gate(0.95, stakes)[0])


class Render(unittest.TestCase):
    def test_table_part_unchanged(self):
        out = fo_route.route(fo_route.DEMO, roster(), {"backend": "off"})
        text = fo_route.render(out)
        self.assertTrue(text.startswith(DEMO_OFF_TABLE + "\n"), text)
        self.assertEqual(text[len(DEMO_OFF_TABLE):],
                         "\n\nnext step per task:\n"
                         "  repo_sweep: review one, effort low\n"
                         "  estimate_review: review two, effort high\n"
                         "  arithmetic_audit: review tests, effort low")

    def test_cli_text(self):
        with Isolated() as iso:
            p = run_fo(iso.home, "route", "--demo", env_extra={"FO_JEV_BACKEND": "off"})
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertTrue(p.stdout.startswith(DEMO_OFF_TABLE + "\n"), p.stdout)
            self.assertTrue(p.stdout.endswith("  arithmetic_audit: review tests, effort low\n\n"
                                              "policy: profile frontier (default); review two = 2 reviewers; "
                                              "max rounds 6; fix floor medium\n"), p.stdout)


if __name__ == "__main__":
    unittest.main()
