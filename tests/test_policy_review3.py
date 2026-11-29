"""Cross-vendor review round 3 of the policy change (rulings R1' to R6').

R1': triage reads exact lines only. A line is read after strip() and nothing else: it is an exact
finding, an exact verdict, label-like (any other line with FINDING or VERDICT in it) or prose.
The generator test states the rule with an oracle that is written in a different way (a split,
not a regular expression). Vendor CLIs are fake; the judge is a real local HTTP server; no test
calls a real vendor.
"""

from __future__ import annotations

import json
import os
import pty
import random
import re
import select
import subprocess
import sys
import time
import unittest

from helpers import FO, ROOT, SKILL, Isolated, Server, clean_env, read_json, read_text, run_fo
from test_policy import CONFIG, answer, events, jev_settings, pol, roster
from test_policy_review2 import home_tree, pick, scripted, tri

import fo_policy
import fo_route

LIKE = fo_policy.LABEL_LIKE
SEV, ORG = fo_policy.SEVERITIES, fo_policy.ORIGINS


# ---------- R1': the grammar ----------

def oracle(line: str) -> str:
    """"finding", "verdict", "label-like" or "prose" for one line after strip(). Written with a
    split, not with the regular expression of fo_policy."""
    if line in ("VERDICT | approve", "VERDICT | request_changes"):
        return "verdict"
    parts = line.split(" | ")
    if len(parts) >= 5 and parts[0] == "FINDING" and parts[1] in SEV and parts[2] in ORG:
        loc, title = parts[3], " | ".join(parts[4:])
        path, _, num = loc.rpartition(":")
        if (path and not any(c.isspace() for c in loc) and 1 <= len(num) <= 9
                and all(c in "0123456789" for c in num) and title and not title[0].isspace()
                and "FINDING" not in title and "VERDICT" not in title):
            return "finding"
    return "label-like" if "FINDING" in line or "VERDICT" in line else "prose"


TITLES = ["nit", "the finding is wrong", "verdict: request_changes", "a | b | c", "uses `x`", "**bold** text",
          "EOF`", "trailing |", "café — ok", "finding | high | lower", "see src/finding.py"]
LOCS = ["a.py:1", "src/app.py:12", "./c.py:3", "a:b:7", "x.py:000", "dir/f.md:123456789"]
DECOR = [("- ", ""), ("* ", ""), ("> ", ""), ("1. ", ""), ("1000. ", ""), ("### ", ""), ("| ", " |"), ("`", "`"),
         ("- [ ] ", ""), ("> | ", " |"), ("| | ", " |"), ("", " |"), ("", "."), ("Final: ", ""), ("  ", "  "),
         ("\t", ""), ("", "  ")]
PROSE = ["Looks fine to me.", "finding | high | introduced | a.py:1 | lower case is prose", "Verdict: approve",
         "verdict | approve", "No further findings.", "", "   ", "- [BLOCKER] auth.py:12 bypasses authorization",
         "The Finding at line 9 is a nit.", "| a | table | row |"]


def near_misses(rng) -> list:
    s, o, loc, t = rng.choice(SEV), rng.choice(ORG), rng.choice(LOCS), rng.choice(TITLES)
    return [f"Finding | {s} | {o} | {loc} | {t}", f"FINDING | {s.upper()} | {o} | {loc} | {t}",
            "VERDICT | Approve", "VERDICT | APPROVE", f"FINDING| {s} | {o} | {loc} | {t}",
            f"FINDING |{s} | {o} | {loc} | {t}", f"FINDING  | {s} | {o} | {loc} | {t}", "VERDICT |approve",
            "VERDICT  | approve", f"FINDING | {s} | {o} | extra | {loc} | {t}", "VERDICT | approve | now",
            f"FINDING | {s} | {o} | {loc} | {t} FINDING x", f"FINDING | {s} | {o} | {loc} | PATHFINDING",
            f"FINDING | {s} | {o} | {loc} | the VERDICT", f"FINDING | major | {o} | {loc} | {t}",
            f"FINDING | critical | {o} | {loc} | {t}", f"FINDING | {s} | new | {loc} | {t}",
            "VERDICT | approve.", "VERDICT | approve (all good)", "VERDICT | request_changes please",
            f"FINDING | {s} | {o} | a.py | {t}", f"FINDING | {s} | {o} | a.py:1234567890 | {t}",
            f"FINDING | {s} | {o} | {loc} |", f"FINDING | {s} | {o} | {loc} |  {t}", f"FINDING | {s} | {o} | {loc}",
            f"FINDING | {s} | {o} | {loc} | {t}", f"FINDING | {s} | {o} | a b.py:1 | {t}",
            f"FINDING | {s} | {o} | {loc} | x\x1b[2J", "VERDICT | pending", "FINDINGS | x", "PATHFINDING is slow",
            "VERDICT"]


class R1Grammar(unittest.TestCase):
    def test_generated_answers_keep_invariants_a_b_and_c(self):
        """Over generated answers that mix exact lines, decorated lines, prose and near misses:
        A. a file whose verdict is request_changes has at least one fix now item;
        B. a pre-existing item is never in fix now;
        C. a file with a line that holds FINDING or VERDICT and is not exact never has the verdict
           approve and always has its one label-like item, which quotes the first such line.
        Also: the parsed findings and the verdict are exactly what the oracle says."""
        rng = random.Random(20261129)
        seen = {"label-like files": 0, "approve files": 0, "exact findings": 0, "request_changes files": 0}

        def exact_finding():
            return (f"FINDING | {rng.choice(SEV)} | {rng.choice(ORG)} | {rng.choice(LOCS)} | "
                    f"{rng.choice(TITLES)}")

        def line():
            r = rng.random()
            if r < 0.30:
                return exact_finding()
            if r < 0.42:
                return rng.choice(["VERDICT | approve", "VERDICT | request_changes"])
            if r < 0.57:
                lead, trail = rng.choice(DECOR)
                return lead + rng.choice([exact_finding(), "VERDICT | approve", "VERDICT | request_changes"]) + trail
            if r < 0.75:
                return rng.choice(PROSE)
            return rng.choice(near_misses(rng))

        def clean_file():  # exact lines and prose only: most of these approve
            lines = [rng.choice([exact_finding, lambda: rng.choice(PROSE)])() for _ in range(rng.randint(0, 4))]
            return lines + rng.choice([["VERDICT | approve"], ["VERDICT | approve", "VERDICT | approve"],
                                       ["VERDICT | request_changes"], []])

        for _ in range(3000):
            files = [(f"r{k}", answer(*(clean_file() if rng.random() < 0.4 else
                                        [line() for _ in range(rng.randint(0, 6))])))
                     for k in range(rng.randint(1, 3))]
            profile = rng.choice(fo_policy.PROFILES_ORDER)
            round_n = rng.choice([None, 1, 2, 3, 6, 9])
            d = tri(files, profile, round_n)
            self.assertEqual([i for i in d["fix_now"] if i["origin"] == "pre-existing"], [])  # B
            for (name, text), row in zip(files, d["files"]):
                kinds = [(oracle(raw.strip()), raw.strip()) for raw in text.split("\n")]
                like = [ln for k, ln in kinds if k == "label-like"]
                verdicts = [ln for k, ln in kinds if k == "verdict"]
                want = ("approve" if verdicts and not like and all(v == "VERDICT | approve" for v in verdicts)
                        else "request_changes")
                mine = [i for i in d["fix_now"] if name in i["reviewers"]]
                with self.subTest(text=text):
                    self.assertEqual(row["verdict"], want)
                    self.assertEqual(row["findings"], sum(k == "finding" for k, _ in kinds))
                    if want == "request_changes":  # A
                        self.assertTrue(mine)
                    if like:  # C
                        self.assertEqual(row["verdict"], "request_changes")
                        items = [i for i in mine if i["unlabelled"] and i["reason"].endswith("look like labels "
                                                                                             "but are not exact: read the answer")]
                        self.assertEqual([i["reason"] for i in items], [LIKE.format(n=len(like))])
                        self.assertEqual(items[0]["text"], "".join(c for c in like[0] if c.isprintable())[:200])
                        self.assertEqual(row["unlabelled"], 1)
                seen["label-like files"] += bool(like)
                seen["approve files"] += want == "approve"
                seen["request_changes files"] += want == "request_changes"
                seen["exact findings"] += row["findings"]
        for key, n in seen.items():  # the test is not vacuous: every kind of answer was made many times
            self.assertGreater(n, 500, (key, seen))

    def test_round3_triage_inputs(self):
        low = "FINDING | low | introduced | a.py:1 | nit"
        cases = [  # (finding, answer lines, fix now reasons or (severity, line), verdict)
            ("S1", ["FINDING | low | introduced | a.py:1 | nit **FINDING** | blocker | introduced | b.py:2 | data loss",
                    "VERDICT | approve"], [LIKE.format(n=1)], "request_changes"),
            ("S2/A1", ["| | VERDICT | approve |"], [LIKE.format(n=1)], "request_changes"),
            ("S3", ["VERDICT | approve", "VERDICT | approv"], [LIKE.format(n=1)], "request_changes"),
            ("A2", ["1000. FINDING | blocker | introduced | a.py:1 | lost", "FINDING | high | introduced | b.py:1 | y",
                    "VERDICT | request_changes"], [LIKE.format(n=1), ("high", 1)], "request_changes"),
            ("A8", ["VERDICT | pending", "VERDICT | approve"], [LIKE.format(n=1)], "request_changes"),
            ("A9", ["> | VERDICT | approve |"], [LIKE.format(n=1)], "request_changes"),
            ("A10a", ["FINDING | low | introduced | a.py:1 | nit FINDING | blocker", "VERDICT | approve"],
             [LIKE.format(n=1)], "request_changes"),
            ("A10b", ["FINDING | low | introduced | a.py:1 | PATHFINDING | high | value", "VERDICT | approve"],
             [LIKE.format(n=1)], "request_changes"),
            ("exact", [low, "VERDICT | approve"], [], "approve"),
        ]
        for tag, lines, want, verdict in cases:
            with self.subTest(finding=tag):
                d = tri([("a", answer(*lines))])
                got = [i["reason"] if i["unlabelled"] else (i["severity"], i["line"]) for i in d["fix_now"]]
                self.assertEqual((got, d["files"][0]["verdict"]), (want, verdict))

    def test_no_character_of_a_title_or_a_location_is_removed(self):
        """A17 and the rest of R1': titles and locations are compared exactly."""
        d = tri([(r, answer(f"FINDING | high | introduced | a.py:1 | {t}", "VERDICT | request_changes"))
                 for r, t in (("r1", "EOF"), ("r2", "EOF`"), ("r3", "**EOF**"), ("r4", "EOF |"))])
        self.assertEqual([i["titles"] for i in d["fix_now"]], [["EOF", "EOF`", "**EOF**", "EOF |"]])
        d = tri([("a", answer("FINDING | high | introduced | ./a.py:1 | t", "FINDING | high | introduced | a.py:1 | t",
                              "VERDICT | request_changes"))])
        self.assertEqual(sorted(i["file"] for i in d["fix_now"]), ["./a.py", "a.py"])

    def test_the_labels_block_as_an_answer_has_no_label_like_line(self):
        block = fo_policy.LABELS_BLOCK
        self.assertEqual([ln for ln in block.split("\n") if oracle(ln.strip()) != "prose"], [])
        d = tri([("a", block)])
        self.assertEqual(([i["reason"] for i in d["fix_now"]], d["files"][0]["verdict"]),
                         ([fo_policy.BACKSTOP], "request_changes"))  # no verdict line: the backstop, no label-like item
        d = tri([("a", answer(block, block, "VERDICT | approve"))])  # an echo of the block, twice, then approve
        self.assertEqual((d["fix_now"], d["unlabelled"], d["files"][0]["verdict"]), ([], 0, "approve"))
        for word in ("table", "list marker", "bold", "backticks", "quote", "one label per line", "plain text"):
            self.assertIn(word, " ".join(block.split()))

    def test_an_answer_written_as_the_block_says_has_zero_unlabelled_items(self):
        """Round trip: build the label lines only from what the block tells a reviewer."""
        flat = " ".join(fo_policy.LABELS_BLOCK.split())
        sep = re.search(r'with "( \| )" \(space, pipe, space\)', flat).group(1)
        first = re.search(r"the word (\w+), in upper case letters", flat).group(1).upper()
        last = re.search(r"the word (\w+), in upper case letters, then", flat).group(1).upper()
        sevs = re.search(r"the severity: ([a-z, ]+?) \d\.", flat).group(1).replace(" or ", ", ").split(", ")
        orgs = re.findall(r"\b(introduced|pre-existing) \(", flat)
        words = re.search(r"then (\w+) or (\w+)\.", flat).groups()
        loc = re.search(r"for example (\S+:\d+)\)", flat).group(1)
        self.assertEqual((sevs, sorted(orgs), sorted(words)), (list(SEV), sorted(ORG), ["approve", "request_changes"]))
        for verdict in words:
            lines = [sep.join([first, s, o, loc, f"a short title for {s} {o}"]) for s in sevs for o in orgs]
            d = tri([("a", answer("Some prose first.", *lines, sep.join([last, verdict])))])
            with self.subTest(verdict=verdict):
                self.assertEqual((d["unlabelled"], d["files"][0]["findings"], d["files"][0]["verdict"]),
                                 (0, 8, verdict))

    def test_the_one_label_like_item_quotes_the_first_line_without_control_characters(self):
        long = "FINDING | major | introduced | a.py:1 | \x1b[2J" + "x" * 500
        d = tri([("a", answer("prose", long, "FINDING | high | new | a.py:2 | t", "VERDICT | approve"))])
        items = [i for i in d["fix_now"] if i["unlabelled"]]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["reason"], LIKE.format(n=2))
        self.assertEqual(items[0]["text"], ("FINDING | major | introduced | a.py:1 | [2J" + "x" * 500)[:200])


# ---------- R2': interactive first-time setup keeps the parsed flags ----------

def fo_tty(home: str, *args, answers: str = "") -> tuple:
    """fo.py with a pseudo terminal as stdin and stdout (so setup asks its questions); the answers
    are typed at once. Returns (exit code, terminal output)."""
    master, slave = pty.openpty()
    p = subprocess.Popen([sys.executable, "-I", FO, *args], stdin=slave, stdout=slave, stderr=slave, cwd=home,
                         env=clean_env(home), close_fds=True)
    os.close(slave)
    os.write(master, answers.encode())
    out, end = b"", time.monotonic() + 60
    while time.monotonic() < end:
        ready, _, _ = select.select([master], [], [], 0.2)
        if ready:
            try:
                chunk = os.read(master, 4096)
            except OSError:  # Linux: EIO when the child has closed the terminal
                break
            if not chunk:
                break
            out += chunk
        elif p.poll() is not None:
            break
    code = p.wait(timeout=30)
    os.close(master)
    return code, out.decode("utf-8", "replace")


class R2InteractiveSetup(unittest.TestCase):
    def test_first_time_interactive_setup_saves_every_parsed_flag(self):
        cases = [  # (flags, typed answers, the saved policy and providers that they give)
            (["--jev", "off", "--providers", "codex", "--profile", "cheap", "--max-rounds", "2", "--fix-floor", "medium"],
             "2\n", {"profile": "cheap", "max_rounds": 2, "fix_floor": "medium"}, {"codex"}),
            (["--profile", "fast", "--max-rounds=4"], "off\ncodex\nno\n", {"profile": "fast", "max_rounds": 4},
             {"codex"}),
            (["--fix-floor", "high"], "4\n2\n2\n", {"fix_floor": "high"}, {"claude", "codex"}),
        ]
        for flags, typed, policy, providers in cases:
            with self.subTest(flags=flags), Isolated() as iso:
                code, out = fo_tty(iso.home, "setup", *flags, answers=typed)
                self.assertEqual(code, 0, out)
                self.assertIn("choose 1-", out)  # the interactive path ran
                if "--profile" in flags:  # the summary reads the parsed --profile after the questions
                    self.assertIn(f"policy: profile {policy['profile']} (flag)", out)
                cfg = read_json(os.path.join(iso.home, CONFIG))
                self.assertEqual(cfg["policy"], policy)
                self.assertEqual((cfg["jev"]["backend"], cfg["telemetry"]["enabled"]), ("off", False))
                self.assertEqual({v for v, p in cfg["providers"].items() if p["enabled"]}, providers)
                # a re-run asks nothing and keeps the earlier answers
                code, out = fo_tty(iso.home, "setup", "--max-rounds", "5")
                self.assertEqual(code, 0, out)
                self.assertNotIn("choose 1-", out)
                self.assertEqual(read_json(os.path.join(iso.home, CONFIG))["policy"], {**policy, "max_rounds": 5})


# ---------- R3': a bad FO_PROFILE stops the installer before any work ----------

class R3Install(unittest.TestCase):
    def test_install_with_a_bad_fo_profile_refuses_before_any_work(self):
        with Isolated() as iso, Server(lambda path, body, h: (200, {})) as srv:
            before = home_tree(iso.home)
            p = run_fo(iso.home, "install", env_extra={"FO_PROFILE": "typo", "FO_TUI": "plain", "FO_OPENJEV_URL": srv.url,
                                                       "FO_TELEMETRY_DEBUG": "1"})
            self.assertEqual((p.returncode, p.stdout), (1, ""))
            self.assertEqual(p.stderr.strip(), "config error: FO_PROFILE must be cheap, fast or frontier, not 'typo'")
            self.assertEqual((srv.requests, events(p.stderr), home_tree(iso.home)), ([], [], before))
            p = run_fo(iso.home, "install", env_extra={"FO_PROFILE": "cheap", "FO_TUI": "plain", "FO_OPENJEV_URL": srv.url})
            self.assertIn("FO_PROFILE is set in this shell", p.stdout + p.stderr)  # a valid value: the installer runs


# ---------- R5': a first-request REJECT survives a failed second request ----------

def two_tasks(cands):
    return {"tasks": {"A": {"candidates": cands}, "B": {"candidates": cands}}}


def first_picks(stakes, picks, conf=0.9):
    return lambda body: {q: ({"noul": stakes} if v["type"] == "noul" else
                             {"choice": picks[q.split("_", 1)[1]], "confidence": conf})
                         for q, v in body["questions"].items()}


class R5TwoTasks(unittest.TestCase):
    CASES = [  # (finding, candidates, stakes, first picks, the second reply: None is HTTP 500)
        ("S4", ["fable", "opus"], 0.70, {"A": "sonnet", "B": "fable"}, lambda b: {}),
        ("A5", ["opus", "sonnet"], 0.3, {"A": "haiku", "B": "opus"}, lambda b: {}),
        ("500", ["fable", "opus"], 0.70, {"A": "sonnet", "B": "fable"}, None),
        ("bad", ["fable", "opus"], 0.70, {"A": "sonnet", "B": "fable"},
         lambda b: {"route_B": {"choice": "opus", "confidence": "high"}}),
    ]

    @staticmethod
    def judge(first, second):
        calls = []

        def reply(path, body, headers):
            calls.append(body)
            if len(calls) % 2 == 1:  # every route run makes two requests here
                return 200, {"model": body.get("model"), "answers": first(body)}
            if second is None:
                return 500, {"detail": "down"}
            return 200, {"model": body.get("model"), "answers": second(body)}
        return reply

    def test_the_reject_of_request_one_stays_and_only_the_failed_task_is_missing(self):
        for tag, cands, stakes, picks, second in self.CASES:
            with self.subTest(finding=tag), Isolated(), Server(self.judge(first_picks(stakes, picks), second)) as srv:
                with self.assertRaises(fo_route.PartialRoute) as cm:
                    fo_route.route(two_tasks(cands), roster(), jev_settings(srv.url), policy=pol("cheap"))
                d = cm.exception.decisions
                self.assertEqual((list(d), d["A"]["decision"], d["A"]["model"]), (["A"], "REJECT", picks["A"]))
                self.assertEqual(len(srv.requests), 2)
                self.assertEqual(list(srv.requests[1]["body"]["questions"]), ["route_B"])  # only the task that needs it
                self.assertEqual(type(cm.exception.cause).__name__, "JevError" if second is None else "RouteError")

    def test_without_a_reject_a_failed_second_request_is_a_failed_route(self):
        with Isolated(), Server(self.judge(first_picks(0.70, {"A": "opus", "B": "fable"}), lambda b: {})) as srv:
            with self.assertRaises(fo_route.RouteError) as cm:
                fo_route.route(two_tasks(["fable", "opus"]), roster(), jev_settings(srv.url), policy=pol("cheap"))
            self.assertNotIsInstance(cm.exception, fo_route.PartialRoute)
            # both tasks needed request 2 (fable is above the cap): the first task without an answer is named
            self.assertEqual(str(cm.exception), "invalid judge reply: missing or malformed answers for task A")

    def test_cli_exit_2_prints_the_reject_and_reports_the_failed_task(self):
        for tag, cands, stakes, picks, second in self.CASES[:2]:
            with self.subTest(finding=tag), Isolated() as iso, \
                    Server(self.judge(first_picks(stakes, picks), second)) as srv:
                with open(os.path.join(iso.home, "spec.json"), "w", encoding="utf-8") as f:
                    json.dump(two_tasks(cands), f)
                env = {"FO_JEV_BACKEND": "custom", "FO_JEV_BASE_URL": srv.url, "FO_TELEMETRY_DEBUG": "1"}
                p = run_fo(iso.home, "route", "spec.json", "--profile", "cheap", "--json", env_extra=env)
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertEqual({t: x["decision"] for t, x in json.loads(p.stdout).items()}, {"A": "REJECT"})
                self.assertIn("route failed: invalid judge reply: missing or malformed answers for task B", p.stderr)
                ev = [e for e in events(p.stderr) if e.get("event") == "fo_route"]
                self.assertTrue(all(e["properties"]["ok"] is False for e in ev), ev)
                p = run_fo(iso.home, "route", "spec.json", "--profile", "cheap", env_extra=env)
                self.assertEqual(p.returncode, 2)
                self.assertIn("REJECTED (pick is not an allowed candidate): A", p.stdout)


class R5JudgeUnderACap(unittest.TestCase):
    def test_the_judge_is_within_every_cap(self):
        r = roster()
        for profile in fo_policy.PROFILES_ORDER:
            for others in (["opus"], ["fable"], ["fable", "opus"], ["sonnet", "fable"], ["gpt-6.1-sol"]):
                for stakes in (0.1, 0.49, 0.5, 0.79, 0.8, 1.0):
                    with self.subTest(profile=profile, others=others, stakes=stakes):
                        p = pol(profile)
                        cap = fo_policy.tier_cap(p, stakes)
                        if cap is None:
                            continue
                        kept, removed, guard = fo_policy.cap_candidates(["jev"] + others, r.cap_rank,
                                                                        fo_route.TIER_RANK[cap])
                        self.assertIn("jev", kept)
                        self.assertFalse(guard)  # a candidate survived: the guard is not used
        spec = {"tasks": {"t": {"candidates": ["jev", "opus"], "verifiable_by_code": "FULLY"}}}  # A7, stakes 0.20
        d = fo_route.route(spec, r, {"backend": "off"}, policy=pol("cheap"))["t"]
        alone = fo_route.route({"tasks": {"t": {"candidates": ["jev"], "verifiable_by_code": "FULLY"}}}, r,
                               {"backend": "off"}, policy=pol("cheap"))["t"]
        self.assertEqual((d["model"], d["decision"]), ("jev", alone["decision"]))
        self.assertNotIn("left no candidate", d["why"])
        kept, removed, guard = fo_policy.cap_candidates(["opus"], r.cap_rank, 2)
        self.assertEqual((kept, removed, guard), (["opus"], [], True))  # no candidate left: the guard keeps the lowest


# ---------- R6': the docs say what the code does ----------

def flat(rel):
    return " ".join(read_text(os.path.join(ROOT, rel)).split())


class R6Docs(unittest.TestCase):
    def test_the_parallel_recipe_stops_after_round_one_with_max_rounds_one(self):
        text = flat("skills/frontier-orchestration/references/pipeline.md")
        recipe = text[text.index("## Parallel feature graph"):text.index("Research behind the shape")]
        self.assertIn("With max_rounds 1: review, triage, fix `fix now`, then the STOP choices", recipe)

    def test_the_shipped_review_loop_rule_follows_the_count_and_the_floor(self):
        rules = flat("skills/frontier-orchestration/references/rules.md")
        self.assertNotIn("ship only when both blind reviewers approve", rules.lower())
        self.assertIn("every reviewer of the round approves the same commit", rules)
        self.assertIn("block on introduced findings at or above the fix floor", rules.lower())
        self.assertNotIn("introduced high or medium", rules)

    def test_privacy_says_a_repeated_value_flag_is_refused_and_sends_nothing(self):
        with open(os.path.join(ROOT, "PRIVACY.md"), "rb") as a, \
                open(os.path.join(SKILL, "references", "privacy.md"), "rb") as b:
            self.assertEqual(a.read(), b.read())
        text = flat("PRIVACY.md")
        self.assertNotIn("They use the first copy of a flag that you give two times", text)
        self.assertIn("refuse a flag with a value that you give two times", text)
        with Isolated() as iso:
            for argv in (["route", "--demo", "--profile", "cheap", "--profile", "fast"],
                         ["review", "--reviewers", "codex", "--prompt", "x", "--round", "1", "--round", "2"]):
                p = run_fo(iso.home, *argv, env_extra={"FO_TELEMETRY_DEBUG": "1", "FO_JEV_BACKEND": "off"})
                self.assertEqual((p.returncode, events(p.stderr)), (1, []), argv)

    def test_install_doc_names_what_config_get_reads_and_the_code_agrees(self):
        text = flat("docs/install.md")
        self.assertIn("`fo.py config get` and `fo.py config show` print the defaults, the config file and these "
                      "environment variables: `FO_JEV_BACKEND`, `FO_JEV_BASE_URL`, `FO_JEV_MODEL`, `FO_LEDGER`, "
                      "`FO_LEDGER_LOG` and `FO_TELEMETRY` (off only). They do not show `FO_PROFILE`", text)
        with Isolated() as iso:
            self.assertEqual(run_fo(iso.home, "telemetry", "on").returncode, 0)
            get = lambda key, **env: run_fo(iso.home, "config", "get", key, env_extra=env).stdout.strip()  # noqa: E731
            self.assertEqual(get("telemetry.enabled"), "true")
            self.assertEqual(get("telemetry.enabled", FO_TELEMETRY="off"), "false")
            self.assertEqual(get("jev.backend", FO_JEV_BACKEND="off"), '"off"')
            self.assertEqual(get("jev.model", FO_JEV_MODEL="m-1"), '"m-1"')
            self.assertEqual(get("ledger.path", FO_LEDGER="/tmp/fo-l"), '"/tmp/fo-l"')
            self.assertEqual(get("policy.profile", FO_PROFILE="cheap"), '"frontier"')

    def test_the_help_reference_says_how_a_dash_value_and_help_are_read(self):
        text = flat("skills/frontier-orchestration/references/pipeline.md")
        self.assertIn("A value that starts with one `-` is read as each command read it before this change, "
                      "and `-h` or `--help` anywhere before a bare `--` shows the help and does no work, also "
                      "in the place of a value.", text)

    def test_docs_state_the_exact_grammar(self):
        for rel in ("skills/frontier-orchestration/references/pipeline.md", "docs/how-it-works.md"):
            with self.subTest(path=rel):
                text = flat(rel)
                self.assertIn("look like labels but are not exact", text)
                for gone in ("after the Markdown around it", "first cell", "template line is ignored"):
                    self.assertNotIn(gone, text)
        from fo import HELP
        self.assertIn("label-like", HELP["triage"])
        self.assertNotIn("first cell", HELP["triage"])


if __name__ == "__main__":
    unittest.main()
