"""The optional task graph: `fo_graph.check`, `waves`, `summary`, and `fo.py plan`.

A spec without graph fields must behave exactly as before, so `route --check` on the demo and
on a legacy spec must print the same line as before this change.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import Isolated, run_fo  # noqa: E402

import fo_config  # noqa: E402
import fo_graph  # noqa: E402
import fo_route  # noqa: E402

LEGACY = {"purpose": "p", "policy": "q", "tasks": {
    "draft": {"what": "write it", "context_volume": "low", "output_kind": "prose",
              "candidates": ["sonnet"]},
    "review": {"what": "review it", "needs_independence": "YES", "producer_vendor": "claude",
               "candidates": ["gpt-6.2-sol", "gemini-4-argon"]}}}


def spec(**tasks) -> dict:
    return {"tasks": tasks}


def good() -> dict:
    """A clean graph: two producers in parallel, one integrate, one review, one heavy validate."""
    return spec(
        api={"kind": "produce", "writes": ["src/api/**"], "verify": "make test-api"},
        ui={"kind": "produce", "writes": ["src/ui"], "verify": "make test-ui"},
        merge={"kind": "integrate", "depends_on": ["api", "ui"], "writes": ["src/**"], "verify": "make test"},
        sim={"kind": "validate", "depends_on": ["merge"], "heavy": True, "verify": "make sim"},
        build={"kind": "validate", "depends_on": ["merge"], "heavy": True, "verify": "make build"},
        rev={"kind": "review", "depends_on": ["merge"]},
    )


class Overlap(unittest.TestCase):
    def test_overlapping_pairs(self):
        for a, b in [("src/a.py", "src/a.py"),          # equal
                     ("src/*.py", "src/a.py"),          # fnmatch
                     ("src/a.py", "src/*.py"),          # fnmatch, other order
                     ("src", "src/a/b.py"),             # bare folder covers everything under it
                     ("src/", "src/a/b.py"),            # trailing slash is the same folder
                     ("src/**", "src/a/b/c.py"),        # ** covers everything under it
                     ("src/**", "src"),                 # the folder itself and its content
                     ("src/**", "src/a/**"),            # glob inside glob
                     ("src/a/*.py", "src/**/test_*.py"),
                     ("**", "anything/at/all"),
                     (".", "README.md"),                # the whole repository
                     ("./src/a.py", "src/a.py"),
                     ("Src/A.py", "src/a.py")]:         # case-insensitive file systems
            with self.subTest(a=a, b=b):
                self.assertTrue(fo_graph.overlaps(a, b))
                self.assertTrue(fo_graph.overlaps(b, a))

    def test_disjoint_pairs(self):
        for a, b in [("src/a/**", "src/b/**"),          # disjoint siblings
                     ("src/a", "src/b"),
                     ("src/a", "src/ab"),               # a shared name start is not a folder prefix
                     ("src/a/**", "src/ab/**"),
                     ("src/*.py", "src/*.md"),
                     ("docs/x.md", "src/x.md")]:
            with self.subTest(a=a, b=b):
                self.assertFalse(fo_graph.overlaps(a, b))
                self.assertFalse(fo_graph.overlaps(b, a))


class Check(unittest.TestCase):
    def assertProblem(self, s: dict, *parts):
        problems = fo_graph.check(s)
        self.assertTrue(any(all(p in line for p in parts) for line in problems),
                        f"no problem with {parts} in {problems}")

    def test_no_graph_fields_no_problems(self):
        self.assertEqual(fo_graph.check(fo_route.DEMO), [])
        self.assertEqual(fo_graph.check(LEGACY), [])
        self.assertEqual(fo_graph.check({}), [])
        self.assertEqual(fo_graph.check(good()), [])

    def test_wrong_types(self):
        self.assertProblem(spec(t={"kind": 3}), "t:", "kind must be a string")
        self.assertProblem(spec(t={"depends_on": "u"}, u={}), "t:", "depends_on must be a list")
        self.assertProblem(spec(t={"depends_on": [1]}), "t:", "depends_on must be a list")
        self.assertProblem(spec(t={"writes": "src"}), "t:", "writes must be a list")
        self.assertProblem(spec(t={"verify": ""}), "t:", "verify must be a non-empty string")
        self.assertProblem(spec(t={"verify": "  "}), "t:", "verify must be a non-empty string")
        self.assertProblem(spec(t={"verify": ["make"]}), "t:", "verify must be a non-empty string")
        self.assertProblem(spec(t={"heavy": "yes"}), "t:", "heavy must be true or false")

    def test_unknown_kind(self):
        self.assertProblem(spec(t={"kind": "deploy"}), "t:", "kind 'deploy' is not one of")

    def test_unknown_dependency(self):
        self.assertProblem(spec(t={"depends_on": ["ghost"]}), "t:", "'ghost', which is not a task")

    def test_self_dependency(self):
        self.assertProblem(spec(t={"depends_on": ["t"]}), "t:", "depends on itself")

    def test_cycle_names_its_ids(self):
        s = spec(a={"depends_on": ["c"]}, b={"depends_on": ["a"]}, c={"depends_on": ["b"]},
                 d={"depends_on": ["a"]})
        lines = [p for p in fo_graph.check(s) if "cycle" in p]
        self.assertEqual(lines, ["depends_on has a cycle: a, b, c"])

    def test_bad_write_entries(self):
        for entry, why in [("/etc/passwd", "is absolute"), ("~/x", "is absolute"), ("C:\\x", "is absolute"),
                           ("src/../x", "contains '..'"), ("..", "contains '..'"), ("", "is empty"),
                           ("   ", "is empty"), (5, "is empty")]:
            with self.subTest(entry=entry):
                self.assertProblem(spec(t={"writes": [entry]}), "t:", "writes entry", why)

    def test_parallel_overlap_is_a_problem(self):
        s = spec(a={"writes": ["src/**"]}, b={"writes": ["src/x/y.py"]})
        self.assertProblem(s, "a and b", "writes overlap", "neither task depends on the other")

    def test_ordered_overlap_is_fine(self):
        self.assertEqual(fo_graph.check(spec(a={"writes": ["src/**"]},
                                             b={"writes": ["src/x"], "depends_on": ["a"]})), [])
        # transitive order: c -> b -> a
        self.assertEqual(fo_graph.check(spec(a={"writes": ["src"]}, b={"depends_on": ["a"]},
                                             c={"writes": ["src/z"], "depends_on": ["b"]})), [])

    def test_disjoint_parallel_is_fine(self):
        self.assertEqual(fo_graph.check(spec(a={"writes": ["src/a/**"]}, b={"writes": ["src/b/**"]})), [])

    def test_produce_with_writes_needs_verify(self):
        self.assertProblem(spec(t={"kind": "produce", "writes": ["src"]}), "t:", "needs a verify command")
        self.assertEqual(fo_graph.check(spec(t={"kind": "produce"})), [])  # no writes: nothing to prove

    def test_review_needs_depends_on(self):
        self.assertProblem(spec(t={"kind": "review"}), "t:", "review task needs depends_on")
        self.assertProblem(spec(t={"kind": "review", "depends_on": []}), "t:", "review task needs depends_on")

    def test_two_producers_need_one_integrate(self):
        a = {"kind": "produce", "writes": ["a"], "verify": "v"}
        b = {"kind": "produce", "writes": ["b"], "verify": "v"}
        self.assertProblem(spec(a=a, b=b), "produce tasks a, b", "add one integrate task")
        # an integrate task that misses one producer is not enough
        self.assertProblem(spec(a=a, b=b, m={"kind": "integrate", "depends_on": ["a"]}), "add one integrate task")
        # transitive is enough: m -> v -> b
        ok = spec(a=a, b=b, v={"kind": "validate", "depends_on": ["b"]},
                  m={"kind": "integrate", "depends_on": ["a", "v"]})
        self.assertEqual(fo_graph.check(ok), [])

    def test_task_id_with_control_characters_is_not_echoed_raw(self):
        problems = fo_graph.check({"tasks": {"x\x1b[2Jy": {"kind": "nope\x07"}}})
        self.assertTrue(problems)
        self.assertFalse(any("\x1b" in p or "\x07" in p for p in problems), problems)


class Waves(unittest.TestCase):
    def test_levels_in_file_order(self):
        s = spec(c={"depends_on": ["a", "b"]}, b={}, a={}, d={"depends_on": ["c"]}, e={"depends_on": ["a"]})
        self.assertEqual(fo_graph.waves(s), [["b", "a"], ["c", "e"], ["d"]])

    def test_no_graph_is_one_wave(self):
        self.assertEqual(fo_graph.waves(LEGACY), [["draft", "review"]])
        self.assertEqual(fo_graph.waves({}), [])

    def test_one_heavy_task_per_wave(self):
        s = spec(h1={"heavy": True}, light={}, h2={"heavy": True}, h3={"heavy": True},
                 after={"depends_on": ["h1"]})
        w = fo_graph.waves(s)
        self.assertEqual(w, [["h1", "light"], ["h2", "after"], ["h3"]])
        for wave in w:
            self.assertLessEqual(sum(1 for t in wave if s["tasks"][t].get("heavy")), 1, w)

    def test_cycle_raises(self):
        for s in (spec(a={"depends_on": ["b"]}, b={"depends_on": ["a"]}), spec(a={"depends_on": ["a"]})):
            with self.subTest(s=s):
                with self.assertRaises(fo_graph.GraphError) as ctx:
                    fo_graph.waves(s)
                self.assertIn("cycle", str(ctx.exception))

    def test_summary(self):
        self.assertEqual(fo_graph.waves(good()), [["api", "ui"], ["merge"], ["sim", "rev"], ["build"]])
        self.assertEqual(fo_graph.summary(good()), {"tasks": 6, "waves": 4, "longest_chain": 3, "widest_wave": 2})
        self.assertEqual(fo_graph.summary({}), {"tasks": 0, "waves": 0, "longest_chain": 0, "widest_wave": 0})


class Cli(unittest.TestCase):
    def setUp(self):
        self.box = Isolated()
        self.box.__enter__()
        self.home = self.box.home

    def tearDown(self):
        self.box.__exit__(None, None, None)

    def write(self, data, name="tasks.json") -> str:
        path = os.path.join(self.home, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return path

    def test_no_file_prints_help_and_exits_1(self):
        p = run_fo(self.home, "plan")
        self.assertEqual(p.returncode, 1)
        self.assertIn("usage: fo.py plan", p.stdout)

    def test_plan_prints_waves_and_summary(self):
        p = run_fo(self.home, "plan", self.write(good()))
        self.assertEqual(p.returncode, 0, p.stderr)
        out = p.stdout
        self.assertIn("wave 1\n  api  kind produce", out)
        self.assertIn("    writes: src/api/**", out)
        self.assertIn("    verify: make test-api", out)
        self.assertIn("    depends on: api, ui", out)
        self.assertIn("wave 4\n  build  kind validate (heavy)", out)
        self.assertIn("tasks 6, waves 4, longest chain 3, widest wave 2", out)
        self.assertIn("no speed gain", out)

    def test_plan_json_shape(self):
        p = run_fo(self.home, "plan", self.write(good()), "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        js = json.loads(p.stdout)
        self.assertEqual(set(js), {"waves", "summary", "tasks"})
        self.assertEqual(js["waves"][0], ["api", "ui"])
        self.assertEqual(js["summary"], {"tasks": 6, "waves": 4, "longest_chain": 3, "widest_wave": 2})
        self.assertEqual(js["tasks"]["merge"], {"kind": "integrate", "depends_on": ["api", "ui"],
                                                "writes": ["src/**"], "verify": "make test", "heavy": False})

    def test_problems_exit_1(self):
        bad = spec(a={"kind": "review"}, b={"depends_on": ["b"]})
        p = run_fo(self.home, "plan", self.write(bad))
        self.assertEqual(p.returncode, 1)
        lines = p.stdout.strip().splitlines()
        self.assertTrue(lines and all(x.startswith("problem: ") for x in lines), p.stdout)
        p = run_fo(self.home, "plan", self.write(bad), "--json")
        self.assertEqual(p.returncode, 1)
        self.assertTrue(json.loads(p.stdout)["problems"])

    def test_unreadable_file_exits_1(self):
        p = run_fo(self.home, "plan", os.path.join(self.home, "missing.json"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("plan failed: cannot read", p.stderr)
        self.assertNotIn("Traceback", p.stderr)

    def test_verify_is_never_run(self):
        marker = os.path.join(self.home, "ran")
        s = spec(t={"kind": "produce", "writes": ["x"], "verify": f"touch {marker}"})
        p = run_fo(self.home, "plan", self.write(s))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"verify: touch {marker}", p.stdout)
        self.assertFalse(os.path.exists(marker))

    def test_route_check_unchanged_for_demo_and_legacy(self):
        roster = fo_route.Roster(fo_config.roster(fo_config.load()))
        vendors = ", ".join(sorted({m.get("vendor") for m in roster.models.values()}))
        p = run_fo(self.home, "route", "--check")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(p.stdout, f"roster {len(roster.models)} ids, vendors {vendors}, tasks 3: ok\n")
        p = run_fo(self.home, "route", "--check", self.write(LEGACY))
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(p.stdout, f"roster {len(roster.models)} ids, vendors {vendors}, tasks 2: ok\n")

    def test_route_check_reports_graph_problems(self):
        s = {"tasks": {"a": {"candidates": ["sonnet"], "kind": "review"}}}
        p = run_fo(self.home, "route", "--check", self.write(s))
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("problem: a: a review task needs depends_on", p.stdout)
        self.assertIn(": FAIL", p.stdout)


if __name__ == "__main__":
    unittest.main()
