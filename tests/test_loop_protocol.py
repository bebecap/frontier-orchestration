"""The loop protocol (Gate B): fixed prompt blocks that `fo.py review` adds, and the recipe.

Every text that `fo.py review` adds is a fixed block from fo_policy, in one order: the packet, the
known residue (`--residue FILE`), the fix-round scope (`--scope fix`), the severity scale and the
label block. The severity scale and the label block come with `--labels` (the default). No block
has a label word in upper case, so an echo of the blocks is prose for triage. The recipe (SKILL.md
section 8 and references/pipeline.md) says which flags each round uses. Vendor CLIs are fake shell
scripts; no test calls a real vendor.
"""

from __future__ import annotations

import os
import re
import time
import unittest

from helpers import FO, ROOT, SKILL, Isolated, Server, read_text, run_fo
from test_policy import RUN, LedgerBase, ReviewBox, events, pol, write_config

import fo_policy
import fo_review
import fo_telemetry

BLOCKS = {"SEVERITY_BLOCK": fo_policy.SEVERITY_BLOCK, "SCOPE_FIX_BLOCK": fo_policy.SCOPE_FIX_BLOCK,
          "RESIDUE_HEAD": fo_policy.RESIDUE_HEAD}
CLASSES = ("independence", "refusal", "escalation", "round cap", "telemetry", "privacy")
PACKET = "the packet\nline two\n"


def flat(text: str) -> str:
    return " ".join(text.split())


def tail(packet: str, *blocks: str) -> str:
    return packet.rstrip("\n") + "\n\n" + "\n\n".join(blocks) + "\n"


def write(box, name: str, data) -> str:
    path = os.path.join(box.home, name)
    with open(path, "wb") as f:
        f.write(data.encode("utf-8") if isinstance(data, str) else data)
    return path


def answer_file(text: str) -> dict:
    return {"file": "a", "reviewer": "r", "read": True, "text": text, "reason": None}


class Blocks(unittest.TestCase):
    def test_new_block_constants(self):
        for name, block in BLOCKS.items():
            with self.subTest(block=name):
                self.assertFalse(any(w in block for w in fo_policy.LABEL_WORDS))
                self.assertEqual(fo_policy.parse_answer(block, "x"), ([], [], "request_changes"))
                self.assertTrue(block.startswith("---\n"))
                self.assertFalse(block.endswith("\n"))
        # The whole scale, line by line: dropping a condition from it must turn this test red.
        self.assertEqual(fo_policy.SEVERITY_BLOCK.split("\n"), [
            "---",
            "Use this severity scale in every round.",
            "high: a real user loses work, data or a real blocker; a safety rule that the packet names is",
            "relaxed; a limit that the project sets is passed with no reason; data is sent that must not be",
            "sent; or a normal command crashes or corrupts state.",
            "A defect that needs a contrived config, which the owner must write by hand and which hurts only",
            "the owner, is at most medium."])
        fix = flat(fo_policy.SCOPE_FIX_BLOCK)
        for word in ("fix diff", "closure list", "pre-existing", "introduced", "safety rule"):
            self.assertIn(word, fix)
        self.assertIn("out of scope", flat(fo_policy.RESIDUE_HEAD))

    def test_scope_fix_origin_cases(self):
        """Rulings: an open closure item is reported again with the severity written in its item
        and the origin introduced, wherever it is, by a rule that stands before and apart from the
        origin rules, so no "first rule that applies" can skip it; it wins over the residue list
        and the severity scale, also for a protected item. Only a defect that is neither on the
        closure list nor in the fix diff is pre-existing; a protected class is introduced everywhere."""
        fix = flat(fo_policy.SCOPE_FIX_BLOCK)
        self.assertIn("Each item of the closure list starts with its earlier severity.", fix)
        closure = ("The closure rule comes first and stands apart from the origin rules below. It wins over the "
                   "residue list, the severity scale and the origin rules: report each item of the closure list "
                   "that the fix does not close again, with the severity written at the start of the item and "
                   "the origin introduced, wherever its line is. This is also true when the item is a defect of "
                   "origin rule 1, and when the residue list names the item.")
        self.assertIn(closure, fix)
        rules = fix[fix.index("Give every other finding its origin"):]
        self.assertLess(fix.index(closure), fix.index("Give every other finding its origin"))
        self.assertNotIn("does not close", rules)  # no numbered rule can catch an open closure item first
        self.assertIn(f"1. The origin of {fo_policy.PROTECTED} is introduced, wherever it is.", rules)
        self.assertIn("2. A defect in the fix diff: the origin introduced.", rules)
        self.assertIn("3. A defect that is not on the closure list and not in the fix diff: the origin "
                      "pre-existing.", rules)
        self.assertNotIn("4.", rules)
        self.assertNotIn('"this change" means the fix diff', fix)  # it would make an open closure item old

    def test_residue_never_hides_a_protected_class(self):
        """Ruling: the protected classes win over the residue list; one phrase in both blocks.
        Ruling T1: the full phrase is pinned as a literal, so a deleted clause turns this red."""
        self.assertEqual(fo_policy.PROTECTED,
                         "a defect that relaxes a safety rule that the packet names (for example independence, a "
                         "refusal or an escalation that must happen, a round cap, telemetry or privacy), passes a "
                         "limit that the project sets, or sends data that must not be sent")
        res, fix = flat(fo_policy.RESIDUE_HEAD), flat(fo_policy.SCOPE_FIX_BLOCK)
        for word in CLASSES:
            with self.subTest(word=word):
                self.assertIn(word, fo_policy.PROTECTED)
        self.assertIn(fo_policy.PROTECTED, res)
        self.assertIn(fo_policy.PROTECTED, fix)
        self.assertIn(f"The safety rules come first: always report {fo_policy.PROTECTED}, also when an item "
                      "below names it.", res)
        self.assertLess(res.index("Do not report an item below again"), res.index("The safety rules come first"))


class Prompt(unittest.TestCase):
    def stdin_of(self, *flags, packet=PACKET, box=None):
        own = box is None
        box = box or ReviewBox()
        try:
            p = box.run("--reviewers", "codex:m1", "--prompt", packet, *flags)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            return box.stdin("m1"), p
        finally:
            if own:
                box.__exit__()

    def test_default_prompt_has_severity_then_labels(self):
        want = tail(PACKET, fo_policy.SEVERITY_BLOCK, fo_policy.LABELS_BLOCK)
        for flags in ((), ("--round", "1"), ("--round", "6"), ("--labels",)):
            with self.subTest(flags=flags):
                self.assertEqual(self.stdin_of(*flags)[0], want)

    def test_scope_full_changes_nothing(self):
        with ReviewBox() as a, ReviewBox() as b:
            pa = a.run("--reviewers", "codex:gpt-6.1-sol", "--prompt", PACKET, "--json")
            pb = b.run("--reviewers", "codex:gpt-6.1-sol", "--prompt", PACKET, "--json", "--scope", "full")
            self.assertEqual((pa.returncode, pb.returncode), (0, 0), pb.stderr)
            self.assertEqual(a.stdin("gpt-6.1-sol"), b.stdin("gpt-6.1-sol"))
            self.assertEqual((pa.stderr, pb.stderr), ("", ""))
            import json
            ja, jb = json.loads(pa.stdout), json.loads(pb.stdout)
            self.assertEqual(sorted(ja), sorted(jb))
            self.assertEqual((ja["all_ok"], jb["all_ok"]), (True, True))
            stable = lambda rows: [{k: v for k, v in r.items() if k not in ("seconds", "out_file")} for r in rows]
            self.assertEqual(stable(ja["reviewers"]), stable(jb["reviewers"]))
            self.assertEqual([r["status"] for r in jb["reviewers"]], ["ok"])
            for box, j in ((a, ja), (b, jb)):  # the paths differ per home; each must name its answer
                for r in j["reviewers"]:
                    path = r.get("out_file")
                    self.assertTrue(isinstance(path, str) and path.startswith(box.home), r)
                    self.assertTrue(os.path.isfile(path), r)
                    self.assertEqual(read_text(path), "REVIEW gpt-6.1-sol\n", r)  # the answer, not the input

    def test_block_order(self):
        sev, lab = fo_policy.SEVERITY_BLOCK, fo_policy.LABELS_BLOCK
        self.assertEqual(self.stdin_of("--scope", "fix")[0], tail(PACKET, fo_policy.SCOPE_FIX_BLOCK, sev, lab))
        with ReviewBox() as box:
            write(box, "residue.md", "- item one, a.py:3\n- item two\n\n")
            got = self.stdin_of("--scope", "fix", "--residue", "residue.md", box=box)[0]
            residue = fo_policy.RESIDUE_HEAD + "\n" + "- item one, a.py:3\n- item two"
            self.assertEqual(got, tail(PACKET, residue, fo_policy.SCOPE_FIX_BLOCK, sev, lab))

    def test_residue_reaches_a_full_scope_review(self):
        """Design finding: a default full-scope review must not drop the residue."""
        for flags in ((), ("--scope", "full")):
            with self.subTest(flags=flags), ReviewBox() as box:
                write(box, "residue.md", "known: the old cache is slow\n")
                got = self.stdin_of("--residue", "residue.md", *flags, box=box)[0]
                self.assertEqual(got, tail(PACKET, fo_policy.RESIDUE_HEAD + "\nknown: the old cache is slow",
                                           fo_policy.SEVERITY_BLOCK, fo_policy.LABELS_BLOCK))

    def test_no_labels_still_sends_the_packet_unchanged(self):
        for flags in (("--no-labels",), ("--no-labels", "--scope", "full")):
            with self.subTest(flags=flags):
                self.assertEqual(self.stdin_of(*flags)[0], PACKET)


class Refusals(unittest.TestCase):
    def refused(self, box, *flags, want: str):
        p = box.run("--reviewers", "codex:m1", "--prompt", "x", *flags)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(p.stderr, f"review refused: {want}\n")
        self.assertFalse(box.ran(), "a reviewer started")

    def test_scope_bad_value_refused(self):
        with ReviewBox() as box:
            for value in ("partial", "FIX", "fix "):
                with self.subTest(value=value):
                    self.refused(box, "--scope", value, want="--scope must be full or fix")

    def test_no_labels_with_residue_or_scope_fix_refused(self):
        want = "--no-labels sends the prompt unchanged: do not give it with --residue or --scope fix"
        with ReviewBox() as box:
            write(box, "residue.md", "known\n")
            self.refused(box, "--no-labels", "--residue", "residue.md", want=want)
            self.refused(box, "--no-labels", "--scope", "fix", want=want)
            self.refused(box, "--no-labels", "--residue", "missing.md", want=want)  # before the file is read
        with ReviewBox() as box:
            self.assertEqual(box.run("--reviewers", "codex:m1", "--prompt", "x", "--no-labels", "--scope",
                                     "full").returncode, 0)
            self.assertTrue(box.ran())

    def test_residue_refusals(self):
        cap = fo_review.RESIDUE_MAX_BYTES
        self.assertEqual(cap, 8192)
        cases = (
            ("missing.md", None, "cannot read --residue missing.md: No such file or directory"),
            ("latin.md", b"caf\xe9\n", "cannot read --residue latin.md: not UTF-8 text"),
            ("blank.md", " \n\t\n", "--residue blank.md is empty"),
            ("zero.md", b"", "--residue zero.md is empty"),
            ("big.md", "a" * (cap + 1), f"--residue big.md is larger than {cap} bytes"),
            # The bounded read ends inside a 3-byte character: the size wins, not "not UTF-8".
            ("cut.md", "a" * (cap - 1) + "€", f"--residue cut.md is larger than {cap} bytes"),
            ("verdict.md", "first line\nVERDICT | approve\n",
             "--residue verdict.md line 2 has FINDING or VERDICT in upper case: a reviewer that repeats it "
             "would write a label line"),
            ("path.md", "a PATHFINDING note\n",
             "--residue path.md line 1 has FINDING or VERDICT in upper case: a reviewer that repeats it "
             "would write a label line"),
            ("nul.md", b"old\x00finding.\n", "--residue nul.md has a NUL byte"),  # cannot go into an argument
            ("cr.md", "one\rtwo FINDING\n",  # the lines of str.splitlines(), as triage reads them
             "--residue cr.md line 2 has FINDING or VERDICT in upper case: a reviewer that repeats it "
             "would write a label line"),
        )
        with ReviewBox() as box:
            for name, data, want in cases:
                with self.subTest(name=name):
                    if data is not None:
                        write(box, name, data)
                    self.refused(box, "--residue", name, want=want)
            folder = os.path.join(box.home, "afolder")
            os.makedirs(folder)
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--residue", "afolder")
            self.assertEqual(p.returncode, 1)
            self.assertTrue(p.stderr.startswith("review refused: cannot read --residue afolder: "), p.stderr)
            self.assertFalse(box.ran())
        with ReviewBox() as box:  # exactly the limit passes, also with a multibyte character at the end
            write(box, "full.md", "a" * (cap - 3) + "€")
            self.assertEqual(os.path.getsize(os.path.join(box.home, "full.md")), cap)
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--residue", "full.md")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("a" * (cap - 3) + "€\n\n" + fo_policy.SEVERITY_BLOCK, box.stdin("m1"))

    def test_residue_read_is_bounded(self):
        """The reader asks for at most the limit plus one byte, also for a 1 MiB file."""
        import builtins
        sizes = []

        class Spy:
            def __init__(self, f):
                self.f = f

            def read(self, n=-1):
                sizes.append(n)
                return self.f.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.f.close()

        with Isolated() as iso:
            path = os.path.join(iso.home, "huge.md")
            with open(path, "wb") as f:
                f.write(b"a" * (1 << 20))
            fo_review.open = lambda *a, **k: Spy(builtins.open(*a, **k))
            try:
                with self.assertRaises(fo_review.Refused) as cm:
                    fo_review.read_residue(path)
            finally:
                del fo_review.open
        self.assertIn("is larger than 8192 bytes", str(cm.exception))
        self.assertEqual(sizes, [fo_review.RESIDUE_MAX_BYTES + 1])

    def test_residue_checked_after_the_prompt(self):
        with ReviewBox() as box:
            self.refused(box, "--residue", "missing.md", "--prompt-file", "nope.md",
                         want="cannot read --prompt-file nope.md: No such file or directory")

    def test_a_stop_comes_before_the_residue_read(self):
        with ReviewBox() as box:
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--round", "7", "--residue", "missing.md")
            self.assertEqual(p.returncode, 1)
            self.assertTrue(p.stderr.startswith("STOP: round 7"), p.stderr)
            self.assertFalse(box.ran())


class Echo(unittest.TestCase):
    def test_echo_of_every_block_is_prose(self):
        blocks = (fo_policy.RESIDUE_HEAD, fo_policy.SCOPE_FIX_BLOCK, fo_policy.SEVERITY_BLOCK, fo_policy.LABELS_BLOCK)
        text = "\n".join(blocks + blocks + ("VERDICT | approve",))
        d = fo_policy.triage([answer_file(text)], pol())
        self.assertEqual((d["fix_now"], d["unlabelled"], d["files"][0]["verdict"]), ([], 0, "approve"))

    def test_echo_of_an_assembled_fix_packet_reopens_nothing(self):
        """Design finding: the closure list is prose (a plain sentence with its location), so a
        reviewer that echoes the whole fix packet and approves gives zero findings."""
        closure = ("Closure list:\n"
                   "- The cache key ignored the user id at app/cache.py:41. The fix adds the id to the key.\n"
                   "- A refusal sent an event at app/cli.py:88. The fix moves the check before the send.\n")
        residue = "- The old importer is slow on large files (owner accepted).\n"
        packet = "Fix diff: base abc123 to def456.\n" + closure
        with ReviewBox() as box:
            write(box, "residue.md", residue)
            p = box.run("--reviewers", "codex:m1", "--prompt", packet, "--scope", "fix", "--residue", "residue.md",
                        "--round", "2")
            self.assertEqual(p.returncode, 0, p.stderr)
            prompt = box.stdin("m1")
        self.assertIn(closure.rstrip("\n"), prompt)
        d = fo_policy.triage([answer_file(prompt + "\nEach closure item is closed.\n" + prompt + "VERDICT | approve\n")],
                             pol(), round_n=2)
        self.assertEqual((d["files"][0]["findings"], d["fix_now"], d["owner_decision"], d["deferred"],
                          d["unlabelled"], d["files"][0]["verdict"]), (0, [], [], [], 0, "approve"))
        # The control: a closure entry copied as a label line reopens the gate on an echo.
        copied = packet + "FINDING | blocker | introduced | app/cache.py:41 | key ignores the user id\n"
        d = fo_policy.triage([answer_file(copied + "VERDICT | approve\n")], pol(), round_n=2)
        self.assertEqual([i["file"] for i in d["fix_now"]], ["app/cache.py"])


class UpperCaseLabelWordsInProse(unittest.TestCase):
    """Ruling B2: the closure list and the backlog list are prose that the tool does not parse.
    The recipe forbids the two upper-case label words there, as --residue refuses them. These two
    sentences of the reviewers are plain sentences with a location, and an echo of either one
    turns an approval into request_changes."""

    SENTENCES = ("At fo_policy.py:343, VERDICT_LINES accepts an approval that bypasses the test.",
                 "The VERDICT parser allowed an empty answer at app/check.py:12.")

    def test_the_two_sentences_reopen_an_approval_on_echo(self):
        for text in self.SENTENCES:
            with self.subTest(text=text):
                d = fo_policy.triage([answer_file("Closure list:\n- high: " + text + "\nVERDICT | approve\n")],
                                     pol(), round_n=2)
                self.assertEqual((d["files"][0]["verdict"], d["unlabelled"]), ("request_changes", 1))

    def test_the_same_rule_refuses_them_as_residue(self):
        for text in self.SENTENCES:
            with self.subTest(text=text), Isolated() as iso:
                path = os.path.join(iso.home, "r.md")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text + "\n")
                with self.assertRaises(fo_review.Refused) as cm:
                    fo_review.read_residue(path)
                self.assertIn("has FINDING or VERDICT in upper case", str(cm.exception))

    def test_the_recipe_forbids_them_in_the_closure_and_backlog_lists(self):
        for where in (SKILL_LOOP, PIPE_LOOP):
            with self.subTest(path=where[0]):
                loop = section(*where)
                self.assertIn("The closure list and the backlog list, as a --residue FILE, never hold FINDING or "
                              "VERDICT in upper case", loop)
                for text in self.SENTENCES:  # each sentence breaks that rule
                    self.assertTrue(any(w in text for w in fo_policy.LABEL_WORDS))


class Telemetry(unittest.TestCase):
    def send(self, *flags):
        """A real review with telemetry on, to a loopback sink: (exit, audit log, collector rows)."""
        with Isolated() as iso, Server(lambda p, b, h: (204, {})) as srv:
            box = ReviewBox()
            try:
                codex = os.path.join(box.bin, "codex")  # each review takes 2 s or more: duration 1to10s
                text = read_text(codex)
                with open(codex, "w", encoding="utf-8") as f:
                    f.write(text.replace("#!/bin/sh\n", "#!/bin/sh\nsleep 2\n", 1))
                env = dict(box.env, FO_TELEMETRY_ENDPOINT=srv.url + "/api/e", FO_TELEMETRY_KEY="phc_test")
                env.pop("FO_TELEMETRY_DEBUG", None)
                self.assertEqual(run_fo(box.home, "telemetry", "on", env_extra=env).returncode, 0)
                write(box, "residue.md", "known: the old cache is slow\n")
                write(box, "bad.md", "VERDICT | approve\n")
                p = box.run(*flags, env=env)
                deadline = time.time() + 8
                while p.returncode == 0 and not srv.requests and time.time() < deadline:
                    time.sleep(0.05)  # the sender is detached
                time.sleep(0.5)
                os.environ["HOME"] = box.home
                log = fo_telemetry.read_log()
                return p, log, list(srv.requests)
            finally:
                box.__exit__()

    def test_review_event_unchanged_with_new_flags(self):
        base = ["--reviewers", "codex:m1", "--prompt", "x", "--round", "2"]
        p0, log0, sent0 = self.send(*base)
        p1, log1, sent1 = self.send(*base, "--scope", "fix", "--residue", "residue.md")
        self.assertEqual((p0.returncode, p1.returncode), (0, 0), p1.stderr)
        self.assertEqual(([e["event"] for e in log0], [e["event"] for e in log1]), (["fo_review"], ["fo_review"]))
        self.assertEqual(([r["body"]["event"] for r in sent0], [r["body"]["event"] for r in sent1]),
                         (["fo_review"], ["fo_review"]))

        import fo_config
        want = {"$process_person_profile": False, "$geoip_disable": True, "$lib": "frontier-orchestration",
                "schema": fo_telemetry.SCHEMA_VERSION, "fo_version": fo_config.VERSION, "host": "unknown",
                "ok": True, "duration": "1to10s", "n_reviewers": "1", "n_no_verdict": "0",
                "review_claude": "unused", "review_codex": "ok", "review_gemini": "unused"}
        for rows in (sent0, sent1):  # the complete dict, the $ properties too, with a pinned duration
            self.assertEqual(rows[0]["body"]["properties"], want)
        for log in (log0, log1):
            self.assertEqual(log[0]["properties"], want)

    def test_residue_refusal_sends_nothing(self):
        for flags in (("--residue", "bad.md"), ("--residue", "missing.md"), ("--scope", "partial"),
                      ("--no-labels", "--scope", "fix")):
            with self.subTest(flags=flags):
                p, log, sent = self.send("--reviewers", "codex:m1", "--prompt", "x", *flags)
                self.assertEqual(p.returncode, 1)
                self.assertTrue(p.stderr.startswith("review refused: "), p.stderr)
                self.assertEqual((log, sent), ([], []))
        with ReviewBox(FO_TELEMETRY_DEBUG="1") as box:  # the debug path prints an event it would send
            write(box, "bad.md", "VERDICT | approve\n")
            p = box.run("--reviewers", "codex:m1", "--prompt", "x", "--residue", "bad.md")
            self.assertEqual((p.returncode, events(p.stderr)), (1, []))
            p = box.run("--reviewers", "codex:m1", "--prompt", "x")  # the control: a run prints one
            self.assertEqual([e["event"] for e in events(p.stderr)], ["fo_review"])


class Ledger(LedgerBase):
    """The recipe's ledger rule: a fix round that approves while a final full round still follows
    is approve with cause other; final_approve is only for the round that closes the gate. The
    rows are ledger truth: the round cap counts round numbers and does not read them."""

    CHEAP = {"FO_PROFILE": "cheap"}  # cap 3

    def rr(self, home, n, verdict, cause, ok=True):
        held = ("--held", "0") if verdict == "approve" else ()  # the recipe: --held on every approve row
        p = self.fo(home, "run-round", RUN, "--round", str(n), "--reviewer", "codex", "--verdict", verdict,
                    "--cause", cause, *held, env=self.CHEAP)
        self.assertEqual(p.returncode == 0, ok, p.stderr)
        return p

    def test_fix_round_approve_is_other_and_the_final_round_runs(self):
        with ReviewBox(**self.CHEAP) as box:
            self.new_run(box.home)
            self.rr(box.home, 1, "request_changes", "first_review")
            self.rr(box.home, 2, "approve", "other")  # the fix round approves; the final round follows
            p = box.run("--reviewers", "codex:gpt-6.1-sol", "--prompt", "x", "--round", "3")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stderr.splitlines(), [fo_policy.last_round_text(3, pol("cheap"))])
            self.assertTrue(box.ran())
            self.rr(box.home, 3, "approve", "final_approve")

    def test_approve_with_fix_now_items_is_recorded_with_held(self):
        """Ruling B3, with ruling D3: triage gives a `fix now` item under approve; the row of the
        reviewer whose finding held is recorded with --held above 0, as ledger truth. The cap does
        not read it."""
        answer = "FINDING | blocker | introduced | a.py:7 | the draft is lost\nVERDICT | approve\n"
        d = fo_policy.triage([answer_file(answer)], pol("cheap"), round_n=2)
        self.assertEqual((d["files"][0]["verdict"], [i["file"] for i in d["fix_now"]]), ("approve", ["a.py"]))
        with Isolated() as iso:
            self.new_run(iso.home)
            self.rr(iso.home, 1, "request_changes", "first_review")
            p = self.fo(iso.home, "run-round", RUN, "--round", "2", "--reviewer", "codex", "--verdict", "approve",
                        "--cause", "fix_regression", "--findings", "1", "--held", "1", env=self.CHEAP)
            self.assertEqual(p.returncode, 0, p.stderr)
            row = [x for x in read_text(self.note(iso.home)).splitlines() if x.startswith("| 2 |")]
            self.assertEqual([c.strip() for c in row[0].split("|")[3:7]], ["approve", "fix_regression", "1", "1"])
        for rel in ("skills/frontier-orchestration/SKILL.md", "skills/frontier-orchestration/references/pipeline.md",
                    "skills/frontier-orchestration/references/ledger.md"):
            with self.subTest(doc=rel):
                text = flat(read_text(os.path.join(ROOT, rel)))
                self.assertIn(HELD_RULE, text)
                self.assertNotIn("When triage gives any `fix now` item, record the round with", text)
                self.assertNotIn("fix round for the round cap", text)

    def test_final_approve_on_a_fix_round_blocks_the_final_round(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.rr(iso.home, 1, "request_changes", "first_review")
            self.rr(iso.home, 2, "approve", "final_approve")  # under the cap 3 of cheap
            p = self.rr(iso.home, 3, "approve", "final_approve", ok=False)
            self.assertIn("round 2 has cause final_approve, so no round can follow it", p.stderr)


# ---------- help and docs ----------

def section(rel: str, start: str, end: str) -> str:
    text = flat(read_text(os.path.join(ROOT, rel)))
    i = text.index(start)
    return text[i:text.index(end, i)]


SKILL_LOOP = ("skills/frontier-orchestration/SKILL.md", "**Code ship-gate loop:**", "## 9.")
PIPE_LOOP = ("skills/frontier-orchestration/references/pipeline.md", "## Code ship-gate loop", "## Policy profiles")
PIPE_GRAPH = ("skills/frontier-orchestration/references/pipeline.md", "## Parallel feature graph",
              "Research behind the shape")


class HelpAndDocs(unittest.TestCase):
    def test_help_names_scope_and_residue(self):
        import fo
        HELP, USAGE = fo.HELP, fo.__doc__
        help_ = flat(HELP["review"])
        for text in ("--scope full|fix", "full (default): review the whole change", "--residue FILE",
                     "at most 8192 bytes", "add the severity scale and the finding label block (default)",
                     "send the prompt unchanged (not with --residue or --scope fix)"):
            self.assertIn(text, help_)
        self.assertIn("[--scope full|fix] [--residue FILE] [--labels | --no-labels]", flat(USAGE))
        for flag in ("--scope", "--residue"):
            self.assertIn(flag, fo_review.VALUE_FLAGS)

    def test_loop_docs_name_the_protocol(self):
        for where in (SKILL_LOOP, PIPE_LOOP):
            loop = section(*where)
            with self.subTest(path=where[0]):
                for text in ("--scope fix", "design pass", "final full-scope round", "never closes the gate",
                             "not measured", "about 500 changed lines", "ONE different-vendor reviewer",
                             "the `effort` field of the route", "--residue FILE",
                             "every reviewer of that round approves the same commit"):
                    self.assertIn(text, loop)
                # Design pass: a completion condition, and no round of the loop.
                self.assertIn("run fo.py triage on its answers and resolve every `fix now` item in the spec, or "
                              "record a ruling against it, before the build starts", loop)
                # Closure list and residue are prose; only owner-accepted items are residue.
                self.assertIn("Write each closure entry as a plain sentence that starts with its earlier severity "
                              "in lower case and gives its location", loop)
                self.assertIn("never copy a label line or a verdict line", loop)
                self.assertIn("only items that the owner accepted", loop)
                # The final round covers the whole gate and carries the open backlog.
                self.assertIn("from the original base of the gate to the final commit", loop)
                self.assertIn("each backlog item at blocker or high that is not resolved", loop)
                # The ledger: a clean fix round is approve + other; final_approve closes the gate.
                self.assertIn("verdict approve and cause other", loop)
                self.assertIn("cause final_approve only for the round that closes the gate", loop)
                # One round number for review, triage and run-round.
                self.assertIn("N is the review round number of this gate: review, triage and run-round get the "
                              "same N", loop)
                self.assertIn("review `tests` (0 reviewers)", loop)
                self.assertLess(loop.index("design pass"), loop.index("--scope fix"))
                self.assertLess(loop.index("--scope fix"), loop.index("final full-scope round"))
        graph = section(*PIPE_GRAPH)
        self.assertIn("tests -> run the check, no model review: no design pass and no model rounds", graph)
        self.assertIn("--scope fix", graph)
        self.assertIn("final full-scope round", graph)
        # The close rule says where it applies: only a full-scope round closes the gate.
        skill = flat(read_text(os.path.join(SKILL, "SKILL.md")))
        self.assertIn("The gate closes when every reviewer of that round approves the same commit, in a "
                      "full-scope round: a `--scope fix` round never closes the gate (§8).", skill)
        self.assertNotIn("into the run note as the residue", skill)  # residue is only what the owner accepted
        self.assertIn("closes when every reviewer of that round approves the same commit, in a full-scope round; "
                      "a `--scope fix` round never closes the gate.",
                      flat(read_text(os.path.join(SKILL, "references", "providers.md"))))
        self.assertIn("every reviewer of that round approves the same commit, in a full-scope round.",
                      flat(read_text(os.path.join(ROOT, "README.md"))))
        rules = flat(read_text(os.path.join(SKILL, "references", "rules.md")))
        self.assertIn("every reviewer of the round approves the same commit. A `--scope fix` round never closes "
                      "the gate.", rules)
        ledger = flat(read_text(os.path.join(SKILL, "references", "ledger.md")))
        self.assertIn("A clean fix round (`fo.py review --scope fix`), in which every reviewer approves and triage "
                      "gives no `fix now` item, while a final full-scope round still follows, gets verdict `approve` "
                      "and cause `other`, with each reviewer's own `--held`. `final_approve` is only for the round "
                      "that closes the "
                      "gate", ledger)
        for rel in ("README.md", "skills/frontier-orchestration/references/providers.md", "docs/providers.md",
                    "CHANGELOG.md"):
            with self.subTest(path=rel):
                text = flat(read_text(os.path.join(ROOT, rel)))
                self.assertIn("--scope fix", text)
                self.assertIn("--residue FILE", text)


HELD_RULE = ("is the number of that reviewer's findings that held (0 for a reviewer that found nothing), never the "
             "round total")
LOOP_BUDGET = ("then after each fix at most ONE --scope fix round (optional), then a full-scope round. When a "
               "full-scope round after a fix still gives `fix now` items: ONE more fix and ONE more full-scope round "
               "at most, then the STOP choices (ship with the residue listed, replace the mechanism, or ask the "
               "owner). The round cap still wins: above it, the STOP choices")


class RoundOneRulings(unittest.TestCase):
    def test_the_last_slot_under_the_cap_is_for_the_full_round(self):
        """Ruling B5, with round numbers (ruling C3): a fix-scoped round starts only while N is below
        the cap; round N equal to the cap is a full-scope round. round_check agrees: N = cap is "last"."""
        self.assertEqual(fo_policy.round_check(3, pol("cheap")), "last")
        self.assertEqual(fo_policy.round_check(2, pol("cheap")), "under")
        rule = ("keep the last round under the cap for a full-scope round: start a --scope fix round only while N is "
                "below the cap. Round N equal to the cap is a full-scope round, with the reviewer count of the route "
                "(review prints the last-round line for it)")
        for where in (SKILL_LOOP, PIPE_LOOP):
            with self.subTest(path=where[0]):
                self.assertIn(rule, section(*where))
        graph = section(*PIPE_GRAPH)
        self.assertIn("N below the cap -> the next round can be a --scope fix round", graph)
        self.assertIn("N at the cap -> the round is a full-scope round, not a --scope fix round", graph)

    def test_agile_rounds_in_both_recipes(self):
        """Gate D: docs only, no config key, design defaults from one run."""
        for rel in ("skills/frontier-orchestration/SKILL.md", "skills/frontier-orchestration/references/pipeline.md"):
            text = flat(read_text(os.path.join(ROOT, rel)))
            with self.subTest(doc=rel):
                for phrase in ("design defaults from one run, not measured over many runs",
                               "route the fix check after the fix exists", "on the real fix diff",
                               "adds a mechanism (a new parse, fallback, lock, cache or flag) or touches a safety rule "
                               "that the packet names",
                               "A fix-scoped approve is a closure check, never a gate",
                               "small-tier reviewer at low effort gives no evidence about new code",
                               "same defect class in the same mechanism", "no patch round",
                               "replace or remove the mechanism", "write one invariant", LOOP_BUDGET):
                    self.assertIn(phrase.lower(), text.lower())
                # The action, not only the condition (ruling Y1).
                self.assertIn("optional: skip it and go to the full-scope round when the fix adds a mechanism",
                              text.lower().replace("optional. skip", "optional: skip"))
        self.assertNotIn("agile", read_text(os.path.join(SKILL, "scripts", "fo_policy.py")).lower())

    def test_x1_every_approve_example_passes_held(self):
        """Ruling X1: a copyable command that records an approve row passes --held."""
        import fo_lessons
        texts = {"run-round help": fo_lessons.DESCRIPTIONS["run-round"]}
        for rel in ("README.md", "skills/frontier-orchestration/SKILL.md",
                    "skills/frontier-orchestration/references/pipeline.md",
                    "skills/frontier-orchestration/references/ledger.md",
                    "skills/frontier-orchestration/references/providers.md", "docs/providers.md"):
            texts[rel] = read_text(os.path.join(ROOT, rel))
        seen = 0
        for where, text in texts.items():
            for cmd in re.sub(r"\\\n\s*", " ", text).splitlines():
                if "run-round" in cmd and re.search(r"--verdict approve(?![|\w])", cmd):
                    seen += 1
                    with self.subTest(doc=where, cmd=cmd.strip()[:60]):
                        self.assertIn("--held", cmd)
        self.assertGreaterEqual(seen, 5)

    def test_x2_run_new_comes_before_the_first_review(self):
        """Ruling X2, kept as ledger hygiene (ruling C3): the run note exists before the first
        round, so each row is recorded right after its triage. No recipe names a --run flag."""
        for where, review in ((SKILL_LOOP, "fo.py review --round N"), (PIPE_LOOP, "fo.py review --round N"),
                              (PIPE_GRAPH, "fo.py review --reviewers")):
            loop = section(*where)
            with self.subTest(path=where[0], start=where[1]):
                self.assertLess(loop.index("fo.py lessons run-new --id RUN"), loop.index(review))
                self.assertNotIn("--run", loop)
        readme = flat(read_text(os.path.join(ROOT, "README.md")))
        self.assertLess(readme.index("FO lessons run-new --id RUN"), readme.index("FO review --reviewers"))
        self.assertNotIn("--run", readme)

    def test_x3_one_loop_budget(self):
        """Ruling X3: the budget is stated once per recipe, and the loop text uses it."""
        for where in (SKILL_LOOP, PIPE_LOOP):
            loop = section(*where)
            with self.subTest(path=where[0]):
                self.assertIn("after each fix, at most ONE --scope fix round (the loop budget, Agile rounds below)",
                              loop)
                self.assertIn("after that --scope fix round, or instead of it, the next review is a full-scope round "
                              "(also when the --scope fix round gives a `fix now` item: fix it first)", loop)
                self.assertIn("When a full-scope round after a fix still gives `fix now` items: ONE more fix and "
                              "ONE more full-scope round at most, then the STOP choices", loop)
                self.assertIn("the round cap is the hard limit", loop)
        self.assertIn("then at most ONE --scope fix round on the new frozen commit", section(*PIPE_GRAPH))
        self.assertIn("When a full-scope round after a fix still gives `fix now` items: ONE more fix and ONE more "
                      "full-scope round at most, then the STOP choices", section(*PIPE_GRAPH))
        for rel in ("README.md", "skills/frontier-orchestration/SKILL.md",
                    "skills/frontier-orchestration/references/pipeline.md"):
            text = flat(read_text(os.path.join(ROOT, rel)))
            with self.subTest(doc=rel):
                for gone in ("repeat until", "until the fix reviewer approves", "fix, fix rounds, then",
                             "at most one fix round,", "the round cap is the budget", "--run", "fix-round count",
                             "triage --round K"):
                    self.assertNotIn(gone, text)
        for rel in ("skills/frontier-orchestration/SKILL.md", "skills/frontier-orchestration/references/pipeline.md"):
            with self.subTest(doc=rel):
                self.assertEqual(flat(read_text(os.path.join(ROOT, rel))).count(LOOP_BUDGET), 1)

    def test_x4_setup_profile_lines_match_the_table(self):
        """Ruling X4: each option line of the profile question is built from fo_policy.PROFILES."""
        words = {1: "one", 2: "two"}
        text = flat(read_text(os.path.join(ROOT, "commands", "setup.md")))
        for p in fo_policy.PROFILES_ORDER:
            k = fo_policy.PROFILES[p]
            high = f"at stakes {fo_policy.HIGH_STAKES:.2f} and above"
            tier = "no tier cap" if k["tier_cap_low"] is None else \
                f"model tier up to {k['tier_cap_low']} below stakes {fo_policy.LOW_TIER_LINE:.2f}"
            rev = f"{words[k['reviewers_two']]} reviewer{'s' if k['reviewers_two'] > 1 else ''} where the route says two"
            if k["reviewers_two_high"] != k["reviewers_two"]:
                rev += f", {words[k['reviewers_two_high']]} {high}"
            eff = "no effort cap" if k["effort_cap"] is None else f"effort up to {k['effort_cap']}"
            if k["effort_cap_high"] != k["effort_cap"]:
                eff += f", {k['effort_cap_high']} {high}"
            want = (f"- `{p}`{' (default)' if p == fo_policy.DEFAULT_PROFILE else ''}: {tier}; {rev}; {eff}; "
                    f"a {k['review_timeout_s']}-second review timeout; round cap {k['max_rounds']}.")
            with self.subTest(profile=p):
                self.assertIn(want, text)

    def test_setup_offers_one_optional_profile_question(self):
        text = flat(read_text(os.path.join(ROOT, "commands", "setup.md")))
        self.assertIn("After the required answers, offer the user ONE optional question: the review profile", text)
        for option in ("- `cheap`:", "- `fast`:", "- `frontier` (default):"):
            self.assertIn(option, text)
        self.assertIn("`--max-rounds N` and `--fix-floor F` stay flags only: never ask them", text)
        self.assertIn("Add `--profile P` only when the user picked a profile", text)
        # Ruling C5: setup without --profile keeps the stored profile (fo.py cmd_setup sets
        # policy.profile only from the flag), so a skipped question does not select frontier.
        self.assertIn("The user can skip it: then the profile that is already set stays (`frontier` on a new "
                      "install).", text)
        self.assertIn("Without `--profile`, setup keeps the profile that is already set in the config", text)
        self.assertNotIn("the profile is then `frontier`", text)
        caps = {p: fo_policy.resolve({"policy": {"profile": p}}, {})["max_rounds"] for p in ("cheap", "fast", "frontier")}
        for p, cap in caps.items():
            self.assertRegex(text, rf"`{p}`(?: \(default\))?: [^`]*round cap {cap}\.")

    def test_full_scope_promises_no_origin_override(self):
        """Ruling B4: only the fix-round block sets a protected origin; in a full-scope round the
        label block alone decides it, so a protected defect from before the gate goes to owner decision."""
        pipe = flat(read_text(os.path.join(SKILL, "references", "pipeline.md")))
        self.assertNotIn("a defect that relaxes one is reported with the origin introduced, also when the residue "
                         "names it", pipe)
        for rel in ("skills/frontier-orchestration/references/pipeline.md",
                    "skills/frontier-orchestration/references/providers.md", "CHANGELOG.md"):
            with self.subTest(doc=rel):
                self.assertIn("in a full-scope round the label block alone decides the origin",
                              flat(read_text(os.path.join(ROOT, rel))))

    def test_the_route_count_is_for_full_scope_rounds(self):
        """Ruling B6."""
        prov = flat(read_text(os.path.join(SKILL, "references", "providers.md")))
        self.assertIn("In a full-scope round (round 1 and the final round), give as many reviewers as the "
                      "`reviewers` field of the route (or `fo.py policy`) says; a `--scope fix` round uses ONE "
                      "different-vendor reviewer.", prov)
        self.assertNotIn("- Give as many reviewers as the `reviewers` field", prov)

    def test_the_closure_entry_starts_with_its_severity(self):
        """Ruling B1, the recipe side: the blind fix reviewer can only repeat a severity it is given."""
        for where in (SKILL_LOOP, PIPE_LOOP):
            with self.subTest(path=where[0]):
                self.assertIn("Write each closure entry as a plain sentence that starts with its earlier severity "
                              "in lower case and gives its location, for example \"blocker: saving an untitled draft "
                              "clears its contents at editor.py:41\"; never copy a label line or a verdict line",
                              section(*where))


class RoundSixRulings(unittest.TestCase):
    DOCS = ("README.md", "skills/frontier-orchestration/SKILL.md",
            "skills/frontier-orchestration/references/pipeline.md",
            "skills/frontier-orchestration/references/ledger.md")

    def test_d3_held_is_per_reviewer(self):
        """Ruling D3: --held on a row is that reviewer's count, never the round total. Every doc that
        states it uses one sentence, and no copyable row records more held findings than it found
        (run-round refuses that), nor a held count on an approve row that found nothing."""
        import fo_lessons
        texts = {"run-round help": fo_lessons.DESCRIPTIONS["run-round"]}
        for rel in self.DOCS + ("CHANGELOG.md", "skills/frontier-orchestration/references/providers.md",
                                "docs/providers.md"):
            texts[rel] = read_text(os.path.join(ROOT, rel))
        for rel in self.DOCS:
            with self.subTest(doc=rel):
                text = flat(texts[rel])
                self.assertIn(HELD_RULE, text)
                self.assertNotIn("the `fix now` count", text)
                self.assertNotIn("record the round with --held above 0", text.replace("`", ""))
        seen = 0
        for where, text in texts.items():
            for cmd in re.sub(r"\\\n\s*", " ", text).splitlines():
                held = re.search(r"--held (\d+)", cmd)
                found = re.search(r"--findings (\d+)", cmd)
                if "run-round" not in cmd or not held:
                    continue
                seen += 1
                with self.subTest(doc=where, cmd=cmd.strip()[:70]):
                    if found:
                        self.assertLessEqual(int(held.group(1)), int(found.group(1)))
                    if found and int(found.group(1)) == 0:
                        self.assertEqual(held.group(1), "0")
        self.assertGreaterEqual(seen, 8)

    def test_d1_design_pass_is_optional(self):
        """Ruling D1: the design pass is optional, never for a `review=tests` route; the README skips
        the fix-scoped round with the words of SKILL.md section 8."""
        readme = flat(read_text(os.path.join(ROOT, "README.md")))
        self.assertIn("The design pass on the spec is optional, and only for a change that touches a safety rule "
                      "or a route with reviewers; it does not apply to a route that gives `review=tests`.", readme)
        self.assertNotIn("do one design pass on the spec", readme)
        skip = ("The fix-scoped round is optional: skip it and go to the full-scope round when the fix adds a "
                "mechanism (a new parse, fallback, lock, cache or flag) or touches a safety rule that the packet "
                "names.")
        self.assertIn(skip, readme)
        self.assertIn(skip, flat(read_text(os.path.join(SKILL, "SKILL.md"))))
        budget = ("one optional design pass (one reviewer, before code; only for a change that touches a safety rule "
                  "or a route with reviewers, never for a route that gives `review=tests`)")
        for where in (SKILL_LOOP, PIPE_LOOP):
            with self.subTest(path=where[0]):
                self.assertIn("DESIGN, before the build, optional (the loop budget, Agile rounds below)",
                              section(*where))
        for rel in ("skills/frontier-orchestration/SKILL.md", "skills/frontier-orchestration/references/pipeline.md"):
            with self.subTest(doc=rel):
                self.assertIn(budget, flat(read_text(os.path.join(ROOT, rel))))

    def test_d2_backlog_never_holds_a_fix_now_item(self):
        """Ruling D2: the backlog takes only what triage defers or gives to the owner; in a fix round an
        open closure item and a protected defect are `fix now` (a full-scope round leaves the origin to
        the label block, ruling B4)."""
        rule = ("the backlog: write into the run note each finding outside the fix that triage gives as `deferred` "
                "or `owner decision`. In a --scope fix round, an open closure item and a protected defect (one that "
                "relaxes a safety rule that the packet names) come back as introduced: triage gives them as `fix now` "
                "at or above the fix floor (fix them, never put them in the backlog) and as `deferred` below it")
        for where in (SKILL_LOOP, PIPE_LOOP):
            with self.subTest(path=where[0]):
                loop = section(*where)
                self.assertIn(rule, loop)
                self.assertNotIn("findings outside the fix reach triage as pre-existing", loop)


if __name__ == "__main__":
    unittest.main()
