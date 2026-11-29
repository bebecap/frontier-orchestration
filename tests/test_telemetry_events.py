"""Telemetry schema 5: one event per command, closed values only, and no event on bad input.

Every event is read with FO_TELEMETRY_DEBUG=1 (printed to stderr, never sent). No test reaches a
collector. Vendor CLIs are fake shell scripts that leave a marker file when they run.
"""

from __future__ import annotations

import contextlib
import fcntl
import io
import itertools
import json
import os
import re
import signal
import stat
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from helpers import FO, ROOT, SCRIPTS, Isolated, Server, read_json, read_text, run_fo

import fo_config
import fo_graph
import fo_lessons
import fo_providers
import fo_review
import fo_route
import fo_telemetry as t

DEBUG = "telemetry debug (not sent): "
RUN = "2026-11-20-demo-telemetry"
SPEC1 = {"tasks": {"t1": {"what": "check a sum", "candidates": ["sonnet"]}}}
BASE_KEYS = {"fo_version", "host"}
CAP = 20000


def events(stderr: str) -> list:
    return [json.loads(line[len(DEBUG):]) for line in stderr.splitlines() if line.startswith(DEBUG)]


def run_dbg(home: str, *argv, env: dict | None = None, stdin: str = "") -> subprocess.CompletedProcess:
    return run_fo(home, *argv, env_extra={"FO_TELEMETRY_DEBUG": "1", "FO_JEV_BACKEND": "off", **(env or {})},
                  stdin=stdin)


def one_event(test: unittest.TestCase, p: subprocess.CompletedProcess, name: str) -> dict:
    evs = events(p.stderr)
    test.assertEqual([e["event"] for e in evs], [name], p.stdout + p.stderr)
    return evs[0]["properties"]


def content(props: dict) -> dict:
    """The sent fields without the fixed ones."""
    return {k: v for k, v in props.items() if not k.startswith("$") and k != "schema"}


def write_json(path: str, data) -> str:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return path


def fake_codex(home: str, exit_code: int = 0) -> dict:
    """A fake codex first on PATH. It touches <home>/codex.ran, then answers like the real one."""
    b = os.path.join(home, "bin")
    os.makedirs(b, exist_ok=True)
    path = os.path.join(b, "codex")
    with open(path, "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\n"
                f'touch "{home}/codex.ran"\n'
                'case "$1" in\n'
                '  login) echo "Logged in using ChatGPT";;\n'
                '  exec) out=""; while [ $# -gt 0 ]; do [ "$1" = "-o" ] && out="$2"; shift; done\n'
                f'        [ {exit_code} -ne 0 ] && {{ echo "fake failure" >&2; exit {exit_code}; }}\n'
                '        echo "CODEX REVIEW" > "$out";;\n'
                'esac\n')
    os.chmod(path, 0o755)
    agy = os.path.join(b, "agy")
    with open(agy, "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\n"
                f'touch "{home}/agy.ran"\n'
                'case "$1" in models) echo "gemini-4-argon-high";; *) echo "AGY REVIEW";; esac\n')
    os.chmod(agy, 0o755)
    return {"PATH": f"{b}:/usr/bin:/bin"}


def tree(root: str) -> dict:
    """Every path under root with its type, mode, link count and bytes: a change shows."""
    out = {}
    for d, dirs, files in os.walk(root):
        for n in dirs + files:
            p = os.path.join(d, n)
            st = os.lstat(p)
            data = None
            if stat.S_ISREG(st.st_mode) and os.access(p, os.R_OK):
                with open(p, "rb") as f:
                    data = f.read()
            out[os.path.relpath(p, root)] = (stat.S_IFMT(st.st_mode), st.st_mode & 0o777, st.st_nlink, data)
    return out


def versions() -> list:
    return read_json(os.path.join(ROOT, "collector", "versions.json"))["versions"]


class PlanEvents(unittest.TestCase):
    def test_plan_ok_event(self):
        with Isolated() as iso:
            write_json("spec.json", SPEC1)
            for argv in (["plan", "spec.json"], ["plan", "spec.json", "--json"]):
                p = run_dbg(iso.home, *argv)
                self.assertEqual(p.returncode, 0, p.stderr)
                props = content(one_event(self, p, "fo_plan"))
                self.assertEqual(set(props), {"fo_version", "host", "ok", "plan_refusal", "n_tasks", "n_waves",
                                              "n_widest"})
                self.assertEqual((props["ok"], props["plan_refusal"], props["n_tasks"], props["n_waves"],
                                  props["n_widest"]), (True, "none", "1", "1", "1"))

    def test_plan_cycle_event(self):
        with Isolated() as iso:
            write_json("spec.json", {"tasks": {"a": {"depends_on": ["b"]}, "b": {"depends_on": ["a"]}}})
            p = run_dbg(iso.home, "plan", "spec.json")
            self.assertEqual(p.returncode, 1)
            props = content(one_event(self, p, "fo_plan"))
            self.assertEqual((props["ok"], props["plan_refusal"], props["n_tasks"]), (False, "cycle", "2-4"))
            self.assertNotIn("n_waves", props)
            self.assertNotIn("n_widest", props)

    def test_plan_two_kinds_is_several(self):
        spec = {"tasks": {"a": {"kind": "bogus", "depends_on": ["b"]}, "b": {"depends_on": ["a"]}}}
        self.assertEqual(fo_graph.kinds(spec), ["cycle", "field"])
        self.assertEqual(t.plan_props(2, fo_graph.kinds(spec))["plan_refusal"], "several")
        with Isolated() as iso:
            write_json("spec.json", spec)
            props = content(one_event(self, run_dbg(iso.home, "plan", "spec.json"), "fo_plan"))
            self.assertEqual((props["ok"], props["plan_refusal"]), (False, "several"))
        # every rule kind has its own name
        cases = {
            "write_overlap": {"a": {"writes": ["src/x"]}, "b": {"writes": ["src/x"]}},
            "verify_missing": {"a": {"kind": "produce", "writes": ["src/x"]}},
            "review_no_deps": {"a": {"kind": "review"}},
            "integrate_missing": {"a": {"kind": "produce", "writes": ["a/**"], "verify": "make a"},
                                  "b": {"kind": "produce", "writes": ["b/**"], "verify": "make b"}},
            "field": {"a": {"heavy": "yes"}},
        }
        for kind, tasks in cases.items():
            with self.subTest(kind=kind):
                self.assertEqual(fo_graph.kinds({"tasks": tasks}), [kind])
                self.assertEqual(len(fo_graph.check({"tasks": tasks})), len(fo_graph._check({"tasks": tasks})))

    def test_plan_bad_spec_shapes_never_raise(self):
        for spec in ([], "text", 3, None, {"tasks": []}, {"tasks": "x"}, {}):
            with self.subTest(spec=spec):
                self.assertEqual(fo_graph.task_count(spec), 0)
                self.assertEqual(fo_graph.kinds(spec), [])
        self.assertEqual(fo_graph.task_count({"tasks": {"a": {}, "b": 3}}), 2)
        self.assertEqual(fo_graph.kinds({"tasks": {"a": {}, "b": 3}}), ["field"])


class RouteEvents(unittest.TestCase):
    FIVE = ("n_escalate", "n_reject", "n_review_tests", "n_review_one", "n_review_two")

    def test_route_demo_and_spec_events(self):
        with Isolated() as iso:
            props = content(one_event(self, run_dbg(iso.home, "route", "--demo"), "fo_route"))
            self.assertEqual((props["ok"], props["error_kind"], props["n_tasks"]), (True, "none", "demo"))
            self.assertIn(props["duration"], t.ENUMS["duration"])
            for k in self.FIVE:
                self.assertIn(props[k], ("0", "1plus"), k)
            write_json("spec.json", SPEC1)
            p = run_dbg(iso.home, "route", "spec.json")
            self.assertEqual(p.returncode, 0, p.stderr)
            props = content(one_event(self, p, "fo_route"))
            self.assertEqual(set(props), {"fo_version", "host", "ok", "error_kind", "duration", "n_tasks", *self.FIVE})
            self.assertEqual(props["n_tasks"], "1")
            self.assertEqual(sum(props[k] == "1plus" for k in ("n_review_tests", "n_review_one", "n_review_two")), 1)
        d = {"a": {"decision": "ESCALATE", "review": "two"}, "b": {"decision": "REJECT", "review": None},
             "c": {"decision": "act", "review": "tests"}}
        self.assertEqual(t.route_props(d, False, 3),
                         {"n_tasks": "2-4", "n_escalate": "1plus", "n_reject": "1plus", "n_review_tests": "1plus",
                          "n_review_one": "0", "n_review_two": "1plus"})

    def test_route_failure_event(self):
        with Isolated() as iso:
            write_json("spec.json", {"tasks": {}})
            p = run_dbg(iso.home, "route", "spec.json")
            self.assertEqual(p.returncode, 1)
            props = content(one_event(self, p, "fo_route"))
            self.assertEqual(set(props), {"fo_version", "host", "ok", "error_kind", "duration", "n_tasks"})
            self.assertEqual((props["ok"], props["error_kind"], props["n_tasks"]), (False, "input", "0"))


class LessonsEvents(unittest.TestCase):
    def test_lessons_detail_events(self):
        with Isolated() as iso:
            fo = lambda *a: run_dbg(iso.home, "lessons", *a)  # noqa: E731
            props = content(one_event(self, fo("run-new", "--id", RUN, "--project", "demo", "--artefact", "code",
                                               "--title", "t"), "fo_lessons"))
            self.assertEqual(props, {"fo_version": props["fo_version"], "host": "unknown", "ok": True,
                                     "subcommand": "run-new"})
            props = content(one_event(self, fo("run-time", RUN, "--stage", "review", "--seconds", "700"), "fo_lessons"))
            self.assertEqual((props["subcommand"], props["ok"], props["stage"]), ("run-time", True, "review"))
            fo("run-time", RUN, "--stage", "write", "--seconds", "100")
            props = content(one_event(self, fo("run-close", RUN), "fo_lessons"))
            self.assertEqual((props["subcommand"], props["slowest_stage"], props["recorded_time"]),
                             ("run-close", "review", "10to60m"))
            self.assertNotIn("stage", props)
            props = content(one_event(self, fo("recall", "--all"), "fo_lessons"))
            self.assertEqual((props["subcommand"], props["n_recalled"]), ("recall", "0"))
        self.assertEqual(t.lessons_props({"subcommand": "run-close", "timing": ({}, 0)}, True),
                         {"subcommand": "run-close", "ok": True, "slowest_stage": "none", "recorded_time": "none"})
        self.assertEqual(t.lessons_props({"subcommand": "run-close", "timing": ({"wait": 0.0}, 0)}, True)
                         ["slowest_stage"], "none")
        self.assertEqual(t.lessons_props({"subcommand": "run-close", "timing": ({"fix": 5.0, "wait": 5.0}, 1)}, True)
                         ["slowest_stage"], "fix")  # a tie goes to the stage order, as run-close prints it

    def test_lessons_ledger_failure_sends_ok_false_only(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores folder modes")
        with Isolated() as iso:
            self.assertEqual(run_dbg(iso.home, "lessons", "run-new", "--id", RUN, "--project", "demo", "--artefact",
                                     "code", "--title", "t").returncode, 0)
            runs = os.path.join(fo_config.ledger_paths(fo_config.load())[0], "runs")
            os.chmod(runs, 0o555)
            try:
                p = run_dbg(iso.home, "lessons", "run-time", RUN, "--stage", "write", "--seconds", "1")
            finally:
                os.chmod(runs, 0o755)
            self.assertNotEqual(p.returncode, 0)
            props = content(one_event(self, p, "fo_lessons"))
            self.assertEqual(props, {"fo_version": props["fo_version"], "host": "unknown", "ok": False,
                                     "subcommand": "run-time"})
        self.assertEqual(t.lessons_props({"subcommand": "run-time", "stage": "write", "n_recalled": 3}, False),
                         {"subcommand": "run-time", "ok": False})


class AskEvents(unittest.TestCase):
    def test_ask_tier_vendor_scoped(self):
        cases = [("claude", "top", "other"), ("gemini", "top", "frontier"), ("codex", "opus", "other"),
                 ("claude", "FABLE", "top"), ("claude", "opus", "frontier"), ("claude", "haiku", "small"),
                 ("codex", "Sol", "frontier"), ("codex", "luna", "small"), ("gemini", "flash", "small"),
                 ("codex", "jev", "other"), ("claude", "my private model", "other"), ("claude", None, "default"),
                 ("claude", "", "default")]
        for vendor, model, want in cases:
            with self.subTest(vendor=vendor, model=model):
                self.assertEqual(t.ask_tier_value(vendor, model), want)
        with Isolated() as iso:
            run_fo(iso.home, "config", "set", "providers.claude.enabled", "false")
            p = run_dbg(iso.home, "ask", "claude", "--model", "FABLE", "--prompt", "x")
            self.assertEqual(p.returncode, 1)
            props = content(one_event(self, p, "fo_ask"))
            self.assertEqual(props, {"fo_version": props["fo_version"], "host": "unknown", "ok": False,
                                     "ask_vendor": "claude", "ask_status": "refused", "ask_tier": "top"})

    def test_ask_tier_matches_the_exact_model_id(self):
        # The full model id that a vendor CLI takes ("exact" in the roster) has the tier of its
        # entry, for that vendor only.
        cases = [("claude", "claude-fable-5-2", "top"), ("claude", "claude-opus-5-5", "frontier"),
                 ("claude", "claude-sonnet-5-5", "mid"), ("claude", "claude-haiku-5-5", "small"),
                 ("claude", "CLAUDE-OPUS-5-5", "frontier"), ("codex", "claude-opus-5-5", "other"),
                 ("gemini", "claude-haiku-5-5", "other"), ("claude", "claude-opus-5", "other")]
        for vendor, model, want in cases:
            with self.subTest(vendor=vendor, model=model):
                self.assertEqual(t.ask_tier_value(vendor, model), want)
        with open(os.path.join(fo_config.DATA_DIR, "roster.json"), encoding="utf-8") as f:
            models = json.load(f)["models"]
        with_exact = {mid: e for mid, e in models.items() if isinstance(e, dict) and e.get("exact")}
        self.assertGreaterEqual(len(with_exact), 4, "the shipped roster lists exact ids")
        vendors = ("claude", "codex", "gemini")
        for mid, entry in with_exact.items():
            want = entry["tier"] if entry["tier"] in t.TIERS else "other"
            for vendor in vendors:
                with self.subTest(model=mid, vendor=vendor):
                    self.assertEqual(t.ask_tier_value(vendor, entry["exact"]),
                                     want if vendor == entry["vendor"] else "other")

    def test_ask_failed_status_still_counted(self):
        with Isolated() as iso:
            env = fake_codex(iso.home, exit_code=1)
            p = run_dbg(iso.home, "ask", "codex", "--prompt", "x", "--out", os.path.join(iso.home, "answer.md"), env=env)
            self.assertEqual(p.returncode, 1, p.stderr)
            self.assertTrue(os.path.exists(os.path.join(iso.home, "codex.ran")))
            props = content(one_event(self, p, "fo_ask"))
            self.assertEqual((props["ask_status"], props["ok"], props["ask_tier"]), ("failed", False, "default"))
            self.assertIn(props["duration"], t.ENUMS["duration"])
        with Isolated() as iso:
            b = os.path.join(iso.home, "nostart-bin")
            os.makedirs(b)
            with open(os.path.join(b, "codex"), "w") as f:
                f.write("#!/no/such/interpreter\n")
            os.chmod(os.path.join(b, "codex"), 0o755)
            p = run_dbg(iso.home, "ask", "codex", "--prompt", "x", "--out", os.path.join(iso.home, "answer.md"),
                        env={"PATH": b + ":/usr/bin:/bin"})
            self.assertEqual(p.returncode, 1, p.stderr)
            props = content(one_event(self, p, "fo_ask"))
            self.assertEqual((props["ask_status"], props["ok"]), ("failed", False))


class JevErrorKinds(unittest.TestCase):
    """error_kind names the cause: a config state is "config", never "jev_network"."""

    def test_jev_ping_with_jev_off_is_a_config_error(self):
        with Isolated() as iso:
            p = run_dbg(iso.home, "jev", "ping")  # run_dbg sets FO_JEV_BACKEND=off
            self.assertEqual(p.returncode, 1, p.stderr)
            self.assertIn("Jev is off", p.stderr)
            props = content(one_event(self, p, "fo_jev_ping"))
            self.assertEqual(props, {"fo_version": props["fo_version"], "host": "unknown", "ok": False,
                                     "error_kind": "config"})
            self.assertIn(props["error_kind"], t.ENUMS["error_kind"])

    def test_every_local_refusal_is_config_and_a_bad_reply_is_jev_other(self):
        import fo
        import fo_jev
        # key_source "env" with no such variable: no Keychain read, no key file.
        base = {"backend": "custom", "base_url": "https://jev.invalid", "key_source": "env",
                "api_key_env": "FO_TEST_NO_SUCH_KEY", "keychain_service": None}
        cases = [
            ({**base, "backend": "off"}, None),
            ({**base, "base_url": ""}, None),
            ({**base, "base_url": "http://example.invalid"}, None),        # plain http to a remote host
            ({**base, "base_url": "https://u:p@example.invalid"}, None),       # a user name in the URL
            ({**base, "base_url": "https://[::1"}, None),                  # a URL that cannot be read
            ({**base, "timeout_s": -1}, ""),                               # a bad timeout
            ({**base, "timeout_s": "x"}, ""),
        ]
        with mock.patch.dict(os.environ, {"FO_TEST_NO_SUCH_KEY": ""}):
            for settings, key in cases:
                with self.subTest(settings=settings):
                    with self.assertRaises(fo_jev.JevError) as cm:
                        fo_jev.ask(settings, "s", {}, key=key)
                    self.assertEqual(fo.classify(cm.exception), "config")
            with self.assertRaises(fo_jev.JevError) as cm:
                fo_jev.api_key(base, required=True)
            self.assertEqual(fo.classify(cm.exception), "config")
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "key")
                with open(path, "w") as f:
                    f.write("k")
                os.chmod(path, 0o644)
                for settings in ({**base, "key_source": "file", "api_key_file": path},
                                 {**base, "key_source": "file", "api_key_file": os.path.join(d, "missing")}):
                    with self.subTest(settings=settings), self.assertRaises(fo_jev.JevError) as cm:
                        fo_jev.api_key(settings, required=True)
                    self.assertEqual(fo.classify(cm.exception), "config")
        # A server that answers, but not as Jev: jev_other. One that cannot be reached: jev_network.
        local = {**base, "base_url": None}
        with Server(lambda path, body, headers: (200, {"no": "answers"})) as srv:
            with self.assertRaises(fo_jev.JevError) as cm:
                fo_jev.ask({**local, "base_url": srv.url}, "s", {}, key="")
            self.assertEqual(fo.classify(cm.exception), "jev_other")
        with Server(lambda path, body, headers: (200, {"answers": {"ok": {"noul": "yes"}}})) as srv:
            with self.assertRaises(fo_jev.JevError) as cm:
                fo_jev.ping({**local, "base_url": srv.url, "api_key_env": "", "key_source": "env"})
            self.assertEqual(fo.classify(cm.exception), "jev_other")
        with Server(lambda path, body, headers: (401, {})) as srv:
            with self.assertRaises(fo_jev.JevError) as cm:
                fo_jev.ask({**local, "base_url": srv.url}, "s", {}, key="")
            self.assertEqual(fo.classify(cm.exception), "jev_auth")
        with Server(lambda path, body, headers: (200, {})) as srv:
            url = srv.url
        with self.assertRaises(fo_jev.JevError) as cm:
            fo_jev.ask({**local, "base_url": url, "timeout_s": 5}, "s", {}, key="")  # the server is gone
        self.assertEqual(fo.classify(cm.exception), "jev_network")


class ReviewEvents(unittest.TestCase):
    def test_review_event_through_stats(self):
        with Isolated() as iso:
            env = fake_codex(iso.home)
            p = run_dbg(iso.home, "review", "--reviewers", "codex,gemini", "--prompt", "x", "--out-dir",
                        os.path.join(iso.home, "answers"), env=env)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            props = content(one_event(self, p, "fo_review"))
            self.assertEqual(props, {"fo_version": props["fo_version"], "host": "unknown", "ok": True,
                                     "duration": props["duration"], "n_reviewers": "2", "n_no_verdict": "0",
                                     "review_claude": "unused", "review_codex": "ok", "review_gemini": "ok"})
            self.assertTrue(os.path.exists(os.path.join(iso.home, "codex.ran")))
        rows = [{"vendor": "codex", "status": "ok"}, {"vendor": "codex", "status": "empty"},
                {"vendor": "gemini", "status": "timeout"}]
        self.assertEqual(t.review_props(rows, 700.0),
                         {"ok": False, "duration": "5to15m", "n_reviewers": "3-4", "n_no_verdict": "2plus",
                          "review_claude": "unused", "review_codex": "failed", "review_gemini": "timeout"})

    def test_review_refused_sends_nothing(self):
        with Isolated() as iso:
            p = run_dbg(iso.home, "review", "--reviewers", "nope", "--prompt", "x")
            self.assertEqual(p.returncode, 1)
            self.assertEqual(events(p.stderr), [])
            stats = {}
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(fo_review.run(["--reviewers", "nope", "--prompt", "x"], FO, stats), 1)
            self.assertEqual(stats, {})

    def test_review_children_send_nothing(self):
        """Telemetry on, a real review with two reviewers: one fo_review in the audit log and at the
        collector, and no fo_ask. Each reviewer runs fo.py ask, which would send if run() did not
        pass child_env() (PRIVACY.md: one review is one event). The codex reviewer has a model id
        that the shipped roster does not list: its warning line adds no event and no field."""
        with Isolated() as iso, Server(lambda p, b, h: (204, {})) as srv:
            env = dict(fake_codex(iso.home), FO_TELEMETRY_ENDPOINT=srv.url + "/api/e", FO_TELEMETRY_KEY="phc_test",
                       FO_JEV_BACKEND="off")
            self.assertEqual(run_fo(iso.home, "telemetry", "on", env_extra=env).returncode, 0)
            p = run_fo(iso.home, "review", "--reviewers", "codex:gpt-x,gemini", "--prompt", "x", "--out-dir",
                       os.path.join(iso.home, "answers"), env_extra=env)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(p.stderr.splitlines(), [fo_providers.roster_warning("codex", "other", 1)])
            self.assertTrue(os.path.exists(os.path.join(iso.home, "codex.ran")))
            self.assertTrue(os.path.exists(os.path.join(iso.home, "agy.ran")))
            self.assertEqual([e["event"] for e in t.read_log()], ["fo_review"])
            deadline = time.time() + 8
            while not srv.requests and time.time() < deadline:
                time.sleep(0.05)  # the sender is detached
            time.sleep(1.0)  # a child's sender, if any, has time to arrive
            self.assertEqual([r["body"]["event"] for r in srv.requests], ["fo_review"])
            props = content(srv.requests[0]["body"]["properties"])
            self.assertEqual(props, {"fo_version": props["fo_version"], "host": "unknown", "ok": True,
                                     "duration": props["duration"], "n_reviewers": "2", "n_no_verdict": "0",
                                     "review_claude": "unused", "review_codex": "ok", "review_gemini": "ok"})

    def test_child_env(self):
        with mock.patch.dict(os.environ, {"FO_TELEMETRY_DEBUG": "1", "KEEP_ME": "yes"}):
            env = fo_review.child_env()
        self.assertEqual(env["FO_TELEMETRY_DISABLED"], "1")
        self.assertNotIn("FO_TELEMETRY_DEBUG", env)
        self.assertEqual(env["KEEP_ME"], "yes")
        kids = []
        with mock.patch.object(fo_review.subprocess, "Popen") as popen:
            fo_review.start(["x"], kids, env={"A": "1"})
        self.assertEqual(popen.call_args.kwargs["env"], {"A": "1"})
        for k in kids:
            k["stdout"].close()
            k["stderr"].close()

    def test_review_child_answer_path_refusal_sends_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            entry = os.path.join(d, "fake_fo.py")
            with open(entry, "w", encoding="utf-8") as f:
                f.write("import json, os, sys\n"
                        "vendor = sys.argv[2]\n"
                        "if vendor == 'codex' and os.environ.get('REFUSE') == '1':\n"
                        "    print('ask refused: test', file=sys.stderr)\n"
                        "    sys.exit(3)\n"
                        "print(json.dumps({'status': 'ok', 'model': 'default'}))\n")
            out_dir = os.path.join(d, "answers")
            argv = ["--reviewers", "codex,gemini", "--prompt", "x", "--out-dir", out_dir]
            sink = io.StringIO()
            for refuse, want_code in (("1", 1), ("0", 0)):
                stats = {}
                with mock.patch.dict(os.environ, {"REFUSE": refuse}), contextlib.redirect_stdout(sink), \
                        contextlib.redirect_stderr(sink):
                    self.assertEqual(fo_review.run(argv, entry, stats), want_code)
                if refuse == "1":
                    self.assertEqual(stats, {}, "a reviewer refused its answer path: no event")
                else:
                    self.assertEqual(set(stats), {"rows", "wall"})
                    self.assertEqual([r["status"] for r in stats["rows"]], ["ok", "ok"])


class BadInputSendsNothing(unittest.TestCase):
    """Rule 5.1: a command that stops before its work sends nothing. Ignored words still send."""

    IGNORED = ("bogus", "jsn", "extra.json", '"b"', '"a"')

    def check_row(self, home: str, argv: list, env: dict, expected, *, bad_words=()):
        p = run_dbg(home, *argv, env=env)
        evs = events(p.stderr)
        where = f"fo.py {' '.join(argv)}\n{p.stdout}\n{p.stderr}"
        if expected is None:
            self.assertEqual(evs, [], where)
        else:
            self.assertEqual([e["event"] for e in evs], [expected], where)
            text = json.dumps(evs[0])
            for w in bad_words:
                self.assertNotIn(w, text, where)
        return p

    def test_bad_input_sends_nothing_for_every_command(self):
        def ledger_run(home):
            p = run_fo(home, "lessons", "run-new", "--id", RUN, "--project", "demo", "--artefact", "code",
                       "--title", "t")
            self.assertEqual(p.returncode, 0, p.stderr)
            return {}

        def spec(home):
            write_json(os.path.join(home, "spec.json"), SPEC1)
            return {}

        def codex_off(home):
            self.assertEqual(run_fo(home, "config", "set", "providers.codex.enabled", "false").returncode, 0)
            return {}

        def broken_config(home):
            d = os.path.join(home, ".config", "frontier-orchestration")
            os.makedirs(d)
            with open(os.path.join(d, "config.json"), "w") as f:
                f.write("{not json")
            return {}

        def fresh_snapshot(home):
            # a real, fresh snapshot (no vendor CLI on PATH), so the row starts no background worker
            self.assertEqual(run_fo(home, "refresh", "--wait").returncode, 0)
            return {}

        none = lambda home: {}  # noqa: E731
        rows = [
            # v3 rows: no event
            (["lessons"], none, None), (["lessons", "bogus"], none, None), (["lessons", "add"], none, None),
            (["lessons", "run-time", "X", "--stage", "bogus", "--seconds", "1"], none, None),
            (["lessons", "run-time", RUN, "--stage", "write", "--seconds", "-1"], ledger_run, None),
            (["lessons", "run-time", "Bad Run", "--stage", "write", "--seconds", "1"], none, None),
            (["lessons", "reinforce", "no-such-id", "--run", RUN, "--evidence", "x"], ledger_run, None),
            (["lessons", "run-new", "--id", "BAD", "--project", "p", "--artefact", "x", "--title", "t"], none, None),
            (["route", "missing.json"], none, None), (["route"], none, None), (["route", "--check"], none, None),
            (["plan", "missing.json"], none, None), (["plan"], none, None),
            (["ask", "bogus"], none, None), (["ask", "codex", "--cwd", "/no/such", "--prompt", "x"], none, None),
            (["ask", "codex", "--timeout", "0", "--prompt", "x"], none, None),
            (["ask", "codex", "--prompt", ""], none, None),
            (["review"], none, None), (["review", "--reviewers", "nope", "--prompt", "x"], none, None),
            (["jev", "bogus"], none, None), (["refresh", "--ttl-hours", "x"], none, None),
            (["setup", "--providers", "bogus"], none, None), (["setup", "--telemetry", "maybe"], none, None),
            (["setup", "--jev"], none, None), (["doctor"], broken_config, None),
            (["config", "get"], none, None), (["telemetry", "log", "x"], none, None), (["version"], none, None),
            # v4 rows: no event
            (["jev"], none, None), (["lessons", "recall", "--bogus"], none, None),
            (["review", "--reviewers", "codex", "--prompt", "a", "--prompt", "b"], none, None),
            (["review", "--reviewers", "codex", "--prompt", "a", "--bogus"], none, None),
            # v4 rows: ignored words, the event is sent without them
            (["route", "--demo", "--bogus"], none, "fo_route"),
            (["route", "spec.json", "--jsn"], spec, "fo_route"),
            (["route", "spec.json", "extra.json"], spec, "fo_route"),
            (["plan", "spec.json", "--bogus"], spec, "fo_plan"),
            (["refresh", "--bogus"], fresh_snapshot, "fo_refresh"),
            (["providers", "--bogus"], none, "fo_providers"),
            (["jev", "ping", "extra"], none, "fo_jev_ping"),
            (["ask", "codex", "--prompt", "a", "--prompt", "b"], codex_off, "fo_ask"),
            (["doctor", "--bogus"], none, "fo_doctor"),
            (["setup", "--jev", "off", "--providers", "claude", "--telemetry", "no", "--non-interactive", "--bogus"],
             none, "fo_setup"),
            (["lessons", "recall", "--tags", "a", "--tags", "b"], none, "fo_lessons"),
        ]
        rows += [([cmd, "--help"], none, None) for cmd in ("install", "setup", "doctor", "providers", "ask", "review",
                                                           "route", "plan", "eval", "refresh", "config", "jev",
                                                           "lessons", "telemetry", "version")]
        rows += [(["lessons", sub, "--help"], none, None) for sub in fo_lessons.SUBCOMMANDS]
        for argv, setup, expected in rows:
            with self.subTest(argv=argv), Isolated() as iso:
                env = setup(iso.home)
                p = self.check_row(iso.home, argv, env, expected, bad_words=self.IGNORED)
                if expected == "fo_ask":
                    self.assertEqual(content(events(p.stderr)[0]["properties"])["ask_status"], "refused")
        self.answer_path_rows()

    def answer_path_rows(self):
        """Rule 5.1 item 4, with a real (fake) vendor CLI on PATH: no event, and the CLI never starts."""
        if os.geteuid() == 0:
            return  # root ignores folder and file modes: these rows cannot be set up

        def mkdir(home, *parts, mode=None):
            p = os.path.join(home, *parts)
            os.makedirs(p)
            if mode is not None:
                os.chmod(p, mode)
            return p

        def keep(path, mode=None):
            with open(path, "w") as f:
                f.write("KEEP")
            if mode is not None:
                os.chmod(path, mode)

        def s_adir(h):
            mkdir(h, "adir")

        def s_link(h):
            keep(os.path.join(h, "target.md"))
            os.symlink(os.path.join(h, "target.md"), os.path.join(h, "link.md"))

        def s_hard(h):
            keep(os.path.join(h, "linked.md"))
            os.link(os.path.join(h, "linked.md"), os.path.join(h, "archive.md"))

        def s_locked(h):
            keep(os.path.join(h, "locked.md"), 0o444)

        def s_ro(h):
            mkdir(h, "ro", mode=0o555)

        def s_plain(h):
            keep(os.path.join(h, "plain"))

        def c_adir(h):
            self.assertEqual(os.listdir(os.path.join(h, "adir")), [])

        def c_link(h):
            self.assertEqual(read_text(os.path.join(h, "target.md")), "KEEP")

        def c_hard(h):
            self.assertEqual((read_text(os.path.join(h, "linked.md")), read_text(os.path.join(h, "archive.md"))),
                             ("KEEP", "KEEP"))

        def c_locked(h):
            self.assertEqual(read_text(os.path.join(h, "locked.md")), "KEEP")

        def c_ro(h):
            self.assertEqual(os.listdir(os.path.join(h, "ro")), [])

        def c_none(h):
            pass

        def c_answer(h):
            self.assertEqual(read_text(os.path.join(h, "answer.md")).strip(), "CODEX REVIEW")

        H = "{home}"
        rows = [
            (["ask", "codex", "--prompt", "x", "--out", f"{H}/adir"], s_adir, None, 3, "ask refused: ", c_adir),
            (["ask", "codex", "--prompt", "x", "--out", f"{H}/link.md"], s_link, None, 3, "ask refused: ", c_link),
            (["ask", "codex", "--prompt", "x", "--out", f"{H}/linked.md"], s_hard, None, 3, "ask refused: ", c_hard),
            (["ask", "codex", "--prompt", "x", "--out", f"{H}/locked.md"], s_locked, None, 3, "ask refused: ",
             c_locked),
            (["ask", "codex", "--prompt", "x", "--out", f"{H}/ro/a.md"], s_ro, None, 3, "ask refused: ", c_ro),
            (["ask", "codex", "--prompt", "x", "--out", f"{H}/plain/a.md"], s_plain, None, 3, "ask refused: ",
             c_none),
            (["review", "--reviewers", "codex", "--prompt", "x", "--out-dir", f"{H}/ro"], s_ro, None, 1,
             "review refused: ", c_ro),
            (["review", "--reviewers", "codex", "--prompt", "x", "--out-dir", f"{H}/ro/new"], s_ro, None, 1,
             "review refused: ", c_ro),
            (["ask", "codex", "--prompt", "x", "--out", f"{H}/answer.md"], lambda h: None, "fo_ask", 0, None,
             c_answer),
            (["review", "--reviewers", "codex", "--prompt", "x", "--out-dir", f"{H}/answers"], lambda h: None,
             "fo_review", 0, None, c_none),
        ]
        for argv, setup, expected, code, prefix, after in rows:
            with self.subTest(argv=argv), Isolated() as iso:
                h = iso.home
                env = fake_codex(h)
                setup(h)
                try:
                    p = run_dbg(h, *[a.replace(H, h) for a in argv], env=env)
                    where = f"{argv}\n{p.stdout}\n{p.stderr}"
                    self.assertEqual(p.returncode, code, where)
                    self.assertNotIn("fo.py failed:", p.stderr, where)
                    ran = os.path.exists(os.path.join(h, "codex.ran"))
                    if expected is None:
                        self.assertEqual(events(p.stderr), [], where)
                        self.assertTrue(p.stderr.startswith(prefix), where)
                        self.assertFalse(ran, "the vendor CLI started: " + where)
                    else:
                        props = content(one_event(self, p, expected))
                        self.assertTrue(ran, "the harness did not reach the vendor CLI: " + where)
                        if expected == "fo_ask":
                            self.assertEqual(props["ask_status"], "ok")
                        else:
                            self.assertEqual(props["review_codex"], "ok")
                    after(h)
                finally:
                    for d, dirs, _ in os.walk(h):
                        for n in dirs:
                            os.chmod(os.path.join(d, n), 0o755)

    def test_busy_answer_path_sends_nothing(self):
        with Isolated() as iso:
            env = fake_codex(iso.home)
            out = os.path.join(iso.home, "answer.md")
            with open(out, "w") as f:
                f.write("KEEP")
            self.assertIsNone(fo_providers.answer_path_problem(out), "the early check must pass")
            holder = os.open(out, os.O_RDWR)  # another run holds the path
            fcntl.flock(holder, fcntl.LOCK_EX)
            try:
                p = run_dbg(iso.home, "ask", "codex", "--prompt", "x", "--out", out, env=env)
            finally:
                os.close(holder)
            self.assertEqual(p.returncode, 3, p.stderr)
            self.assertEqual(events(p.stderr), [])
            self.assertTrue(p.stderr.startswith("ask refused: "), p.stderr)
            self.assertIn("another run", p.stderr)
            self.assertFalse(os.path.exists(os.path.join(iso.home, "codex.ran")))
            self.assertEqual(read_text(out), "KEEP")

    def test_run_raises_answer_path_error(self):
        self.assertFalse(issubclass(fo_providers.AnswerPathError, fo_providers.AskError))
        with Isolated() as iso:
            fake_codex(iso.home)
            os.environ["PATH"] = os.path.join(iso.home, "bin") + ":/usr/bin:/bin"
            folder = os.path.join(iso.home, "adir")
            os.makedirs(folder)
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())
            boom = AssertionError("Popen must not be called")
            with mock.patch.object(fo_providers.subprocess, "Popen", side_effect=boom):
                with self.assertRaises(fo_providers.AnswerPathError) as cm:
                    fo_providers.run(fo_config.load(), "codex", "x", out_file=folder, cwd=iso.home, host="unknown")
                self.assertIn("nothing was changed", str(cm.exception))
                with mock.patch.object(fo_providers.os, "makedirs", side_effect=PermissionError(13, "denied")):
                    with self.assertRaises(fo_providers.AnswerPathError) as cm:
                        fo_providers.run(fo_config.load(), "codex", "x", out_file=os.path.join(iso.home, "n", "a.md"),
                                         cwd=iso.home, host="unknown")
                self.assertIn("cannot make the answer folder", str(cm.exception))
            self.assertEqual(signal.pthread_sigmask(signal.SIG_BLOCK, set()), mask)
            self.assertEqual(os.listdir(folder), [])

    def test_answer_path_problem_rules(self):
        as_root = os.geteuid() == 0
        with tempfile.TemporaryDirectory() as d:
            j = lambda *p: os.path.join(d, *p)  # noqa: E731
            os.makedirs(j("folder"))
            with open(j("file.md"), "w") as f:
                f.write("x")
            os.chmod(j("file.md"), 0o600)
            with open(j("two.md"), "w") as f:
                f.write("x")
            os.link(j("two.md"), j("two-b.md"))
            with open(j("ro.md"), "w") as f:
                f.write("x")
            os.chmod(j("ro.md"), 0o444)
            os.symlink(j("file.md"), j("link.md"))
            os.symlink(j("gone.md"), j("dangling.md"))
            os.makedirs(j("rodir"))
            os.chmod(j("rodir"), 0o555)
            try:
                before = tree(d)
                bad = {"folder": j("folder"), "link": j("link.md"), "dangling": j("dangling.md"),
                       "two links": j("two.md"), "under a file": j("file.md", "a.md")}
                if not as_root:
                    bad.update({"0444 file": j("ro.md"), "in a 0555 folder": j("rodir", "a.md"),
                                "under a missing folder in a 0555 folder": j("rodir", "new", "a.md")})
                for why, path in bad.items():
                    with self.subTest(bad=why):
                        self.assertIsNotNone(fo_providers.answer_path_problem(path))
                for path in (j("new.md"), j("missing", "deeper", "a.md"), j("file.md")):
                    with self.subTest(good=path):
                        self.assertIsNone(fo_providers.answer_path_problem(path))
                self.assertEqual(fo_providers.answer_path_problem(j("folder")), "is not a regular file")
                self.assertEqual(fo_providers.answer_path_problem(j("link.md")), "is a symbolic link")
                self.assertEqual(fo_providers.answer_path_problem(j("two.md")), "has other hard links")
                dbad = {"file": j("file.md"), "under a file": j("file.md", "x")}
                if not as_root:
                    dbad.update({"0555": j("rodir"), "new in 0555": j("rodir", "new")})
                for why, path in dbad.items():
                    with self.subTest(dir_bad=why):
                        self.assertIsNotNone(fo_providers.answer_dir_problem(path))
                for path in (j("folder"), j("brand-new"), j("missing", "deeper")):
                    with self.subTest(dir_good=path):
                        self.assertIsNone(fo_providers.answer_dir_problem(path))
                self.assertEqual(tree(d), before, "a read-only check changed the tree")
            finally:
                os.chmod(j("rodir"), 0o755)


class FieldRules(unittest.TestCase):
    def test_canary_never_sent(self):
        word = "zebracanary"
        with Isolated() as iso:
            run = f"2026-11-20-{word}-run"
            write_json("spec.json", {"tasks": {word: {"what": word, "candidates": ["sonnet"],
                                                      "writes": [f"src/{word}/**"], "verify": f"make {word}"}}})
            calls = [["route", "spec.json"], ["plan", "spec.json"],
                     ["lessons", "run-new", "--id", run, "--project", word, "--artefact", "code", "--title", word],
                     ["lessons", "run-time", run, "--stage", "write", "--seconds", "3", "--note", word],
                     ["lessons", "run-close", run], ["lessons", "recall", "--tags", word],
                     ["ask", "codex", "--model", word, "--prompt", word, "--out", os.path.join(iso.home, f"{word}.md")],
                     ["review", "--reviewers", f"codex:{word}", "--prompt", word, "--out-dir",
                      os.path.join(iso.home, word)]]
            env = fake_codex(iso.home)
            seen = 0
            for argv in calls:
                p = run_dbg(iso.home, *argv, env=env)
                for e in events(p.stderr):
                    seen += 1
                    self.assertNotIn(word, json.dumps(e), argv)
            self.assertEqual(seen, len(calls), "every call should have sent one event")

    def test_host_on_every_event_and_setup_only_fields(self):
        with Isolated(FO_TELEMETRY_KEY="phc_x", FO_TELEMETRY_ENDPOINT="https://x.example/e"):
            for event in t.EVENTS:
                props = t.build(event, {"platform": "linux-x86_64", "python": "lt3.11"})["properties"]
                self.assertEqual(props["host"], "unknown", event)
                self.assertIn(props["fo_version"], (*t.RELEASES, "other"))
                if event == "setup":
                    self.assertIn("platform", props)
                    self.assertIn("python", props)
                else:
                    self.assertNotIn("platform", props, event)
                    self.assertNotIn("python", props, event)
            os.environ["FO_HOST"] = "my-laptop"
            self.assertEqual(t.build("route", {})["properties"]["host"], "other")
            os.environ["FO_HOST"] = "codex"
            self.assertEqual(t.build("route", {})["properties"]["host"], "codex")
        for event, keys in t.EVENT_PROPS.items():
            self.assertTrue(BASE_KEYS <= set(keys), event)

    def test_unknown_event_is_dropped(self):
        self.assertEqual(t.clean("evil", {"ok": True}), (None, {}))
        with self.assertRaises(ValueError):
            t.build("evil", {})
        with Isolated(FO_TELEMETRY_DEBUG="1"):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(t.record("evil", {"ok": True}, fo_config.load()), "dropped")
            self.assertEqual(err.getvalue(), "")
            self.assertEqual(t.read_log(), [])

    def test_fo_version_closed(self):
        self.assertIn(fo_config.VERSION, t.RELEASES)
        # Not the reverse: release step 1 lists the next version in the collector before RELEASES has it.
        self.assertIn(fo_config.VERSION, versions())
        with Isolated(FO_TELEMETRY_KEY="phc_x", FO_TELEMETRY_ENDPOINT="https://x.example/e"):
            for odd in ("7.3.2", "0.1.1+acme"):
                with mock.patch.object(fo_config, "VERSION", odd):
                    self.assertEqual(t.build("route", {})["properties"]["fo_version"], "other")
            self.assertEqual(t.build("route", {})["properties"]["fo_version"], fo_config.VERSION)
        self.assertEqual(t.clean("route", {"fo_version": "9.9.9"})[1], {"fo_version": "other"})
        self.assertEqual(t.clean("route", {"fo_version": 7})[1], {})

    def test_bucket_edges(self):
        """Each bucket at and next to its edges, as the design and PRIVACY.md define them."""
        table = [
            (t.duration_bucket, [(0, "lt1s"), (0.999, "lt1s"), (1, "1to10s"), (9.999, "1to10s"),
                                 (10, "10to60s"), (59.9, "10to60s"), (60, "1to5m"), (299.9, "1to5m"),
                                 (300, "5to15m"), (899.9, "5to15m"), (900, "gt15m"), (86400, "gt15m")]),
            (t.size_bucket, [(-1, "0"), (0, "0"), (1, "1"), (2, "2-4"), (4, "2-4"), (5, "5-9"), (9, "5-9"),
                             (10, "10plus"), (500, "10plus")]),
            (t.recalled_bucket, [(0, "0"), (1, "1"), (2, "2-5"), (5, "2-5"), (6, "6plus"), (99, "6plus")]),
            (t.c3_bucket, [(0, "0"), (1, "1"), (2, "2plus"), (9, "2plus")]),
            (t.any_bucket, [(0, "0"), (1, "1plus"), (7, "1plus")]),
            (t.reviewers_bucket, [(1, "1"), (2, "2"), (3, "3-4"), (4, "3-4")]),
        ]
        for fn, rows in table:
            for n, want in rows:
                with self.subTest(fn=fn.__name__, n=n):
                    self.assertEqual(fn(n), want)
        for total, want in [(0, "lt10m"), (599.9, "lt10m"), (600, "10to60m"), (3599.9, "10to60m"),
                            (3600, "1to4h"), (14399.9, "1to4h"), (14400, "gt4h"), (10 ** 6, "gt4h")]:
            with self.subTest(fn="recorded_time_bucket", total=total):
                self.assertEqual(t.recorded_time_bucket(total, 1), want)
        self.assertEqual(t.recorded_time_bucket(0, 0), "none")
        self.assertEqual(t.recorded_time_bucket(5000, 0), "none")

    def test_python_and_platform_buckets_are_total(self):
        for minor in range(0, 21):
            self.assertIn(t.python_bucket((3, minor)), t.ENUMS["python"])
        self.assertEqual([t.python_bucket((3, m)) for m in (9, 10, 11, 12, 13, 14)],
                         ["lt3.11", "lt3.11", "3.11-3.12", "3.11-3.12", "3.13plus", "3.13plus"])
        self.assertIn(t.python_bucket(), t.ENUMS["python"])
        for plat in ("darwin", "linux", "linux2", "win32", "cygwin", "freebsd14", ""):
            for mach in ("arm64", "aarch64", "x86_64", "AMD64", "i386", "riscv64", ""):
                self.assertIn(t.platform_value(plat, mach), t.ENUMS["platform"])
        self.assertEqual(t.platform_value("darwin", "arm64"), "darwin-arm64")
        self.assertEqual(t.platform_value("linux", "aarch64"), "linux-arm64")
        self.assertEqual(t.platform_value("linux", "amd64"), "linux-x86_64")
        self.assertEqual(t.platform_value("win32", "AMD64"), "other")
        self.assertIn(t.platform_value(), t.ENUMS["platform"])

    def test_setup_key_uses_the_build_base(self):
        props = {"ok": True, "jev_backend": "off", "vendors": "claude"}
        key = json.loads(t.setup_key(props))
        self.assertTrue({"platform", "python", "jev_backend", "vendors"} <= set(key), key)
        self.assertFalse({"fo_version", "host"} & set(key))
        base = t.base_props()
        other = next(b for b in t.ENUMS["python"] if b != base["python"])
        before = t.setup_key(props)
        with mock.patch.object(t, "base_props", return_value=dict(base, python=other)):
            after = t.setup_key(props)
        self.assertNotEqual(before, after)
        self.assertEqual(json.loads(after)["python"], other)

    def test_timestamp_is_day(self):
        with Isolated(FO_TELEMETRY_KEY="phc_x", FO_TELEMETRY_ENDPOINT="https://x.example/e"):
            ts = t.build("route", {})["timestamp"]
        self.assertRegex(ts, r"^\d{4}-\d{2}-\d{2}T00:00:00\+00:00$")

    def test_stage_enum_equals_lessons_stages(self):
        self.assertEqual(t.ENUMS["stage"], tuple(fo_lessons.STAGES))
        self.assertEqual(t.ENUMS["slowest_stage"], tuple(fo_lessons.STAGES) + ("none",))
        # Schema 5 is pinned: the subcommands added after it are named in NOT_IN_SCHEMA.
        self.assertEqual(set(t.ENUMS["subcommand"]), set(fo_lessons.SUBCOMMANDS) - set(fo_lessons.NOT_IN_SCHEMA))

    def test_review_status_map_covers_statuses(self):
        for s in fo_review.STATUSES:
            self.assertIn(t.REVIEW_STATUS_MAP[s], t.ENUMS["review_codex"])
        self.assertEqual(t.ENUMS["n_reviewers"][-1], "3-4")
        self.assertEqual(fo_review.MAX_REVIEWERS, 4)

    def test_effort_guard(self):
        attrs = [{}, {"verifiable_by_code": "FULLY"}, {"verifiable_by_code": "partly"}, {"verifiable_by_code": "no"}]
        for i in range(0, 101):
            for a in attrs:
                step = fo_route.next_step(i / 100, a, None)
                self.assertEqual(step["effort"] == "high", step["review"] == "two", (i, a, step))

    def test_empty_groups(self):
        self.assertEqual((t.INTS, t.VENDOR_KEYS, t.VIA, t.STRINGS), ((), (), (), {}))
        self.assertEqual(t.SCHEMA_VERSION, 5)
        self.assertEqual(t.RELEASE_KEYS, ("fo_version",))
        self.assertEqual(t.UNSCOPED, ("fo_version", "host"))
        self.assertEqual(set(t.PROPS), {k for ks in t.EVENT_PROPS.values() for k in ks})
        self.assertEqual(tuple(t.EVENT_PROPS), t.EVENTS)
        for event, keys in t.EVENT_PROPS.items():
            for k in keys:
                self.assertTrue(k in t.ENUMS or k in t.BOOLS or k in t.RELEASE_KEYS, (event, k))

    def test_events_have_record_calls(self):
        recorded, setup_calls = set(), 0
        for name in sorted(os.listdir(SCRIPTS)):
            if name.endswith(".py"):
                src = read_text(os.path.join(SCRIPTS, name))
                recorded |= set(re.findall(r'\brecord\(\s*"([a-z_]+)"', src))
                setup_calls += len(re.findall(r"fo_telemetry\.record_setup\(", src))
        self.assertEqual(recorded, set(t.EVENTS))
        self.assertEqual(setup_calls, 2, "fo.py setup and fo.py install each call record_setup once")


class ConsentText(unittest.TestCase):
    """The consent text that setup and the installer show names every field category, in the
    words that PRIVACY.md uses. Schema 5 asks users to opt in again, so this text must be true."""

    # field -> (words in the consent text, words in PRIVACY.md for that field)
    CATEGORY = {
        "fo_version": ("skill version", "the skill version"),
        "host": ("agent host", "the agent host that runs the command"),
        "ok": ("outcome", "| `ok` | true or false |"),
        "error_kind": ("outcome", "`none` when the ping worked"),
        "plan_refusal": ("outcome", "`none` when the plan passes"),
        "ask_status": ("outcome", "the provider layer refused the ask"),
        "n_no_verdict": ("ranges", "the reviewers with a status other than `ok`"),
        "platform": ("OS and CPU type", "the operating system and the processor"),
        "python": ("Python range", "the Python version in three ranges"),
        "jev_backend": ("decision engine", "the decision engine you chose"),
        "vendors": ("enabled providers", "the providers that are on"),
        "duration": ("ranges", "`lt1s` (below 1 second)"),
        "n_tasks": ("ranges", "the number of tasks in a range"),
        "n_escalate": ("ranges", "whether a decision is ESCALATE"),
        "n_reject": ("ranges", "whether a decision is REJECT"),
        "n_review_tests": ("ranges", "whether a decision has the review tier"),
        "n_review_one": ("ranges", "whether a decision has the review tier"),
        "n_review_two": ("ranges", "whether a decision has the review tier"),
        "n_waves": ("ranges", "the number of waves"),
        "n_widest": ("ranges", "the number of tasks in the widest wave"),
        "n_reviewers": ("ranges", "`n_reviewers`"),
        "review_claude": ("the providers used", "per vendor: `unused`"),
        "review_codex": ("the providers used", "per vendor: `unused`"),
        "review_gemini": ("the providers used", "per vendor: `unused`"),
        "ask_vendor": ("the providers used", "`ask_vendor`"),
        "ask_tier": ("model tier", "the tier of the `--model` you gave"),
        "subcommand": ("subcommand", "`subcommand`"),
        "stage": ("work stage", "`run-time` only"),
        "slowest_stage": ("work stage", "one of the eight stages"),
        "recorded_time": ("ranges", "the sum of the recorded stage times"),
        "n_recalled": ("ranges", "the number of lessons shown"),
    }
    NEVER = ("prompts", "file paths", "model output", "keys", "persistent id")

    def consent(self) -> str:
        return " ".join(t.CONSENT_LINES)

    def test_every_field_has_a_category_in_privacy_and_consent(self):
        privacy = " ".join(read_text(os.path.join(ROOT, "PRIVACY.md")).split())
        self.assertEqual(set(self.CATEGORY), set(t.PROPS), "a new field needs a consent category")
        text = self.consent()
        for field, (consent, doc) in self.CATEGORY.items():
            self.assertIn(f"`{field}`", privacy, field)
            self.assertIn(doc, privacy, field)
            if consent != "ranges":
                self.assertIn(consent, text, field)
        self.assertIn("command name", text)
        self.assertIn("Times as ranges.", text)
        for word in self.NEVER:
            self.assertIn(word, text.split("Never:")[1])
            self.assertIn(word, privacy.split("## What is never sent")[1].split("## ")[0].lower())

    def test_small_counts_are_named_and_no_text_claims_never_exact(self):
        # Some count buckets are the number itself ("0", "1", "2"). The consent text and the
        # docs must say so, and must not claim that no exact count is sent.
        exact = sorted({v for vals in t.ENUMS.values() for v in vals if v.isdigit()}, key=int)
        self.assertEqual(exact, ["0", "1", "2"])
        line = [ln for ln in t.CONSENT_LINES if "may be exact" in ln]
        self.assertEqual(len(line), 1, "one consent line names the counts that may be exact")
        self.assertIn("Counts of " + ", ".join(exact[:-1]) + " or " + exact[-1] + " may be exact", line[0])
        self.assertIn("larger as ranges", line[0])
        privacy = " ".join(read_text(os.path.join(ROOT, "PRIVACY.md")).split())
        self.assertIn("A count of 0, 1 or 2 may be sent as it is; a larger count only as a range.", privacy)
        never = re.compile(r"never exact|no exact count|exact counts?\b(?! above)", re.I)
        texts = {"consent": self.consent(), "module": t.__doc__ or ""}
        for rel in ("PRIVACY.md", "README.md", "CONTRIBUTING.md", "CHANGELOG.md", "llms.txt", "docs/telemetry.md",
                    "skills/frontier-orchestration/SKILL.md", "skills/frontier-orchestration/references/privacy.md"):
            texts[rel] = " ".join(read_text(os.path.join(ROOT, rel)).split())
        for name, body in texts.items():
            # "an exact count of real use" (the counters are not authenticated) is about the
            # collector's totals, not about a sent value.
            body = body.replace("not an exact count of real use", "")
            with self.subTest(name=name):
                self.assertIsNone(never.search(body), name)

    def test_setup_only_fields_follow_setup_also(self):
        only_setup = {k for k in t.EVENT_PROPS["setup"] if all(k not in v for e, v in t.EVENT_PROPS.items()
                                                               if e != "setup")}
        self.assertEqual(only_setup, {"platform", "python", "jev_backend", "vendors"})
        text = self.consent()
        start, end = text.index("Setup also:"), text.index("Ask and review also:")
        for field in only_setup:
            self.assertTrue(start < text.index(self.CATEGORY[field][0]) < end, field)

    def test_lines_fit_the_installer_box(self):
        for line in t.CONSENT_LINES:
            self.assertLessEqual(len(line), 72, line)

    def test_both_prompts_show_the_text(self):
        with Isolated() as iso:
            p = run_fo(iso.home, "setup", "--jev", "off", "--providers", "claude", "--non-interactive")
        self.assertEqual(p.returncode, 3, p.stderr)
        shown = " ".join(p.stdout.split())
        self.assertIn(self.consent(), shown)
        self.assertIn("PRIVACY.md", shown)
        self.assertNotIn("OS, outcome, counts", shown)
        installer = read_text(os.path.join(SCRIPTS, "fo_install.py"))
        self.assertIn("*fo_telemetry.CONSENT_LINES,", installer)
        self.assertIn("references/privacy.md", installer)
        self.assertNotIn("OS, outcome, counts", installer)


class CombinationCap(unittest.TestCase):
    """Section 3.11: each event has at most 20,000 combinations, the stable part included."""

    def test_combination_cap_per_event(self):
        seen = {e: set() for e in t.EVENTS}

        def add(event, props):
            _, safe = t.clean(event, props)
            seen[event].add(tuple(sorted((k, v) for k, v in safe.items() if k not in t.UNSCOPED)))

        walls = (0.5, 5, 30, 120, 600, 2000)
        # setup
        resolved_all = []
        for flags in itertools.product((False, True), repeat=3):
            resolved_all.append({v: {"enabled": f, "via": "cli"} for v, f in zip(fo_config.VENDORS, flags)})
        backends = ("typesafe", "openjev", "codiv", "custom", "off")
        pythons = [t.python_bucket((3, m)) for m in range(0, 21)]
        plats = [t.platform_value(o, m) for o in ("darwin", "linux", "win32", "freebsd")
                 for m in ("arm64", "aarch64", "x86_64", "amd64", "i386")]
        for b in backends:
            cfg = fo_config.deep_merge(fo_config.DEFAULTS, {"jev": {"backend": b}})
            for res in resolved_all:
                for py in pythons:
                    for pl in plats:
                        add("setup", {**t.setup_props(cfg, res), "python": py, "platform": pl})
        # doctor, providers, refresh
        for e in ("doctor", "providers", "refresh"):
            for ok in (True, False):
                add(e, {"ok": ok})
        # jev_ping
        add("jev_ping", {"ok": True, "error_kind": "none"})
        for k in t.ENUMS["error_kind"][1:]:
            add("jev_ping", {"ok": False, "error_kind": k})
        # route
        kinds = [("REJECT", None), ("act", "tests"), ("act", "one"), ("act", "two"), ("ESCALATE", "two")]
        for n in range(1, 13):
            for r in range(1, min(n, len(kinds)) + 1):
                for subset in itertools.combinations(kinds, r):
                    dec = {f"t{i}": {"decision": subset[i % r][0], "review": subset[i % r][1]} for i in range(n)}
                    for w in walls:
                        add("route", {**t.route_props(dec, False, n), "ok": True, "error_kind": "none",
                                      "duration": t.duration_bucket(w)})
                        if n == 3:
                            add("route", {**t.route_props(dec, True, n), "ok": True, "error_kind": "none",
                                          "duration": t.duration_bucket(w)})
        for n in range(0, 13):
            for demo in (False, True):
                for k in t.ENUMS["error_kind"][1:]:
                    for w in walls:
                        add("route", {**t.route_props(None, demo, n), "ok": False, "error_kind": k,
                                      "duration": t.duration_bucket(w)})
        # plan
        refusals = [[k] for k in ("field", "cycle", "write_overlap", "verify_missing", "review_no_deps",
                                  "integrate_missing")] + [["cycle", "field"]]
        for n in range(0, 13):
            for ks in refusals:
                add("plan", t.plan_props(n, ks))
            add("plan", t.plan_props(n, [], late_error=True))
            for w in range(0, n + 1):
                for x in range(0, n + 1):
                    if (n == 0) != (w == 0 or x == 0) or (n and w * x < n):
                        continue
                    add("plan", t.plan_props(n, [], {"waves": w, "widest_wave": x}))
        # review
        rows = [{"vendor": v, "status": s} for v in fo_config.VENDORS for s in fo_review.STATUSES]
        for size in range(1, fo_review.MAX_REVIEWERS + 1):
            for combo in itertools.combinations_with_replacement(range(len(rows)), size):
                for w in walls:
                    add("review", t.review_props([rows[i] for i in combo], w))
        # lessons
        for sub in t.ENUMS["subcommand"]:
            add("lessons", t.lessons_props({"subcommand": sub}, False))
            add("lessons", t.lessons_props({"subcommand": sub}, True))
        for n in range(0, 12):
            add("lessons", t.lessons_props({"subcommand": "recall", "n_recalled": n}, True))
        for s in fo_lessons.STAGES:
            add("lessons", t.lessons_props({"subcommand": "run-time", "stage": s}, True))
        add("lessons", t.lessons_props({"subcommand": "run-close", "timing": ({}, 0)}, True))
        add("lessons", t.lessons_props({"subcommand": "run-close", "timing": ({}, 2)}, True))
        for s in fo_lessons.STAGES:
            for total in (0, 5, 900, 7200, 20000):
                add("lessons", t.lessons_props({"subcommand": "run-close", "timing": ({s: float(total)}, 0)}, True))
        # ask
        roster = read_json(os.path.join(fo_config.DATA_DIR, "roster.json"))["models"]
        models = [None, "free text"] + list(roster) + [a for e in roster.values() for a in e.get("aliases") or []]
        for v in fo_config.VENDORS:
            tiers = {t.ask_tier_value(v, m) for m in models}
            for tier in tiers:
                add("ask", {"ask_vendor": v, "ask_status": "refused", "ok": False, "ask_tier": tier})
                for s in fo_review.STATUSES:
                    for w in walls:
                        add("ask", {"ask_vendor": v, "ask_status": s, "ok": s == "ok", "ask_tier": tier,
                                    "duration": t.duration_bucket(w)})
        stable = len(t.ENUMS["host"]) * (len(versions()) + 1)
        self.assertLessEqual(stable, 20)
        for event in t.EVENTS:
            with self.subTest(event=event):
                self.assertGreater(len(seen[event]), 0)
                self.assertLessEqual(len(seen[event]) * stable, CAP, f"{event}: {len(seen[event])} x {stable}")


if __name__ == "__main__":
    unittest.main()
