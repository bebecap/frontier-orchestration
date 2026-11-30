"""The off-roster model warning of `fo.py ask` and `fo.py review`.

A --model that the shipped roster does not list for that vendor (the rule of the telemetry tier:
fo_telemetry.ask_tier_value gives `other`) gets one warning line on stderr. The call goes on with
the same exit code, stdout and telemetry. The line names the vendor (and for review the reviewer
position), never the model text. It prints only after every input check that can refuse, just
before the vendor CLI (ask) or the first reviewer (review) starts, and a closed or broken stderr
cannot change the result. Vendor CLIs are fake shell scripts.
"""

from __future__ import annotations

import fcntl
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from helpers import FO, ROOT, SKILL, clean_env, read_text

import fo_providers
import fo_telemetry

DEBUG = "telemetry debug (not sent): "
ASK_LINE = ("warning: the model given for codex could not be checked against the shipped roster "
            "(data/roster.json): it is not listed there for codex, or the roster could not be read; "
            "a model outside the roster fails more often; the ask goes on")

# Each fake copies the stderr file of the fo.py that it runs under (PARENT_ERR) when it starts, so
# a test can see what was on stderr before the vendor CLI started.
CODEX = r'''#!/bin/sh
[ -n "$PARENT_ERR" ] && cp "$PARENT_ERR" "$MARKS/err_at_start.codex.$$"
echo "$*" >> "$MARKS/codex.ran"
[ "$1" = exec ] || exit 0
out=""
while [ $# -gt 0 ]; do [ "$1" = "-o" ] && out="$2"; shift; done
cat > /dev/null
echo "CODEX REVIEW" > "$out"
'''
CLAUDE = r'''#!/bin/sh
[ -n "$PARENT_ERR" ] && cp "$PARENT_ERR" "$MARKS/err_at_start.claude.$$"
echo "$*" >> "$MARKS/claude.ran"
cat > /dev/null
echo "CLAUDE REVIEW"
'''


def warnings(text: str) -> list:
    return [line for line in text.splitlines() if line.startswith("warning:")]


class Box:
    """A temp HOME with a fake codex and a fake claude first on PATH."""

    def __init__(self, **env):
        self.tmp = tempfile.TemporaryDirectory()
        base = self.tmp.name
        self.home, self.bin, self.marks = (os.path.join(base, n) for n in ("home", "bin", "marks"))
        for p in (self.home, self.bin, self.marks):
            os.makedirs(p)
        for name, body in (("codex", CODEX), ("claude", CLAUDE)):
            path = os.path.join(self.bin, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write(body)
            os.chmod(path, stat.S_IRWXU)
        self.env = clean_env(self.home, PATH=f"{self.bin}:/usr/bin:/bin", MARKS=self.marks, FO_JEV_BACKEND="off",
                             **env)

    def fo(self, *args, env=None, **kw) -> subprocess.CompletedProcess:
        kw.setdefault("capture_output", True)
        return subprocess.run([sys.executable, "-I", FO, *args], text=True, cwd=self.home,
                              env={**self.env, **(env or {})}, stdin=subprocess.DEVNULL, timeout=120, **kw)

    def fo_err_file(self, *args, env=None) -> tuple:
        """Run with stderr in a file that the fakes copy at start. (process, stderr text)."""
        path = os.path.join(self.marks, "parent.err")
        with open(path, "w", encoding="utf-8") as e:
            p = self.fo(*args, env={"PARENT_ERR": path, **(env or {})}, capture_output=False,
                        stdout=subprocess.PIPE, stderr=e)
        return p, read_text(path)

    def at_start(self, cli: str) -> list:
        return [read_text(os.path.join(self.marks, n)) for n in sorted(os.listdir(self.marks))
                if n.startswith(f"err_at_start.{cli}.")]

    def ran(self, cli: str) -> list:
        p = os.path.join(self.marks, f"{cli}.ran")
        return [line for line in read_text(p).splitlines() if line.startswith(("exec", "-p"))] \
            if os.path.exists(p) else []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.tmp.cleanup()


class AskWarning(unittest.TestCase):
    def test_ask_off_roster_model_warns_once_and_goes_on(self):
        with Box() as box:
            p, err = box.fo_err_file("ask", "codex", "--model", "gpt-x", "--prompt", "x")
            self.assertEqual(p.returncode, 0, err)
            self.assertEqual(err.splitlines(), [ASK_LINE])
            self.assertIn("codex via cli (gpt-x): ok", p.stdout)
            self.assertEqual(len(box.ran("codex")), 1, "the ask did not go on")
            # The line was on stderr before the vendor CLI started.
            self.assertEqual([warnings(t) for t in box.at_start("codex")], [[ASK_LINE]])

    def test_ask_roster_names_do_not_warn(self):
        cases = [("codex", "gpt-6.1-sol"), ("codex", "SOL"), ("claude", "opus"), ("claude", "claude-opus-5-5"),
                 ("codex", None), ("codex", "")]
        with Box() as box:
            for vendor, model in cases:
                with self.subTest(vendor=vendor, model=model):
                    argv = ["ask", vendor, "--prompt", "x"] + (["--model", model] if model is not None else [])
                    p = box.fo(*argv)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    self.assertNotIn("warning:", p.stderr)
                    self.assertNotIn("roster", p.stderr)

    def test_ask_other_vendor_id_warns(self):
        with Box() as box:
            p = box.fo("ask", "codex", "--model", "gemini-4-argon", "--prompt", "x")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(warnings(p.stderr), [ASK_LINE])
            p = box.fo("ask", "claude", "--model", "gpt-6.1-sol", "--prompt", "x")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(warnings(p.stderr), [ASK_LINE.replace("codex", "claude")])

    def test_ask_warning_never_echoes_the_model_text(self):
        with Box() as box:
            for model in ("private-model-name-0123", "line one\nline two \u2028 \x1b[31m" + "z" * 300):
                with self.subTest(model=model[:12]):
                    p = box.fo("ask", "codex", "--model", model, "--prompt", "x", "--json")
                    self.assertEqual(p.returncode, 0, p.stderr)
                    self.assertEqual(p.stderr.splitlines(), [ASK_LINE])
                    self.assertNotIn("private", p.stderr)
                    self.assertNotIn("zzz", p.stderr)

    def test_ask_warning_sends_no_new_telemetry(self):
        with Box(FO_TELEMETRY_DEBUG="1") as box:
            p = box.fo("ask", "codex", "--model", "gpt-x", "--prompt", "x")
            self.assertEqual(p.returncode, 0, p.stderr)
            lines = [line for line in p.stderr.splitlines() if not line.startswith(DEBUG)]
            self.assertEqual(lines, [ASK_LINE])
            evs = [json.loads(line[len(DEBUG):]) for line in p.stderr.splitlines() if line.startswith(DEBUG)]
            self.assertEqual([e["event"] for e in evs], ["fo_ask"])
            props = {k: v for k, v in evs[0]["properties"].items() if not k.startswith("$") and k != "schema"}
            self.assertEqual(props, {"fo_version": props["fo_version"], "host": "unknown", "ok": True,
                                     "ask_vendor": "codex", "ask_status": "ok", "ask_tier": "other",
                                     "duration": props["duration"]})

    def test_ask_refusal_prints_no_warning(self):
        with Box() as box:
            base = ["ask", "codex", "--model", "gpt-x", "--prompt", "x"]
            p = box.fo(*base, "--cwd", os.path.join(box.home, "missing"))
            self.assertEqual(p.returncode, 1)
            self.assertEqual(p.stderr.splitlines(), [f"ask refused: --cwd {os.path.join(box.home, 'missing')} "
                                                     "is not an existing folder"])
            p = box.fo(*base, "--effort")  # a flag with no value, read late
            self.assertNotEqual(p.returncode, 0)
            self.assertEqual(p.stderr.splitlines(), ["--effort needs a value"])
            # A busy answer file: the early check passes, the claim inside the runner refuses.
            busy = os.path.join(box.home, "busy.md")
            with open(busy, "w") as f:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                p = box.fo(*base, "--out", busy)
            self.assertEqual(p.returncode, fo_providers.ANSWER_PATH_EXIT, p.stderr)
            self.assertNotIn("warning:", p.stderr)
            self.assertIn("another run is using this answer file", p.stderr)
            # A disabled vendor: the runner refuses before the CLI starts.
            self.assertEqual(box.fo("config", "set", "providers.codex.enabled", "false").returncode, 0)
            p = box.fo(*base)
            self.assertEqual(p.returncode, 1)
            self.assertEqual(p.stderr.splitlines(), ["ask refused: codex is disabled in the config"])
            self.assertEqual(box.ran("codex"), [])

    def test_ask_closed_or_broken_stderr_does_not_change_the_result(self):
        with Box() as box:
            argv = [sys.executable, "-I", FO, "ask", "codex", "--model", "gpt-x", "--prompt", "x", "--json"]
            # stderr closed at start: Python sets sys.stderr to None, and print() would use stdout.
            p = subprocess.run(argv, cwd=box.home, env=box.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               preexec_fn=lambda: os.close(2), timeout=120)
            self.assertEqual(p.returncode, 0)
            self.assertEqual(json.loads(p.stdout)["status"], "ok")
            self.assertNotIn(b"warning", p.stdout)
            # stderr is a pipe with no reader: a write gives EPIPE.
            r, w = os.pipe()
            os.close(r)
            try:
                p = subprocess.run(argv, cwd=box.home, env=box.env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=w, timeout=120)
            finally:
                os.close(w)
            self.assertEqual(p.returncode, 0)
            self.assertEqual(json.loads(p.stdout)["status"], "ok")
            self.assertEqual(len(box.ran("codex")), 2)

    def test_warn_swallows_every_stderr_error(self):
        class Broken:
            def fileno(self):
                raise OSError("no file")

            def write(self, s):
                raise BrokenPipeError()

            def flush(self):
                raise BrokenPipeError()

        saved = sys.stderr
        try:
            sys.stderr = None
            fo_providers.warn("x")
            sys.stderr = Broken()
            fo_providers.warn("x")
        finally:
            sys.stderr = saved

    def test_warn_never_waits_on_a_full_stderr_pipe(self):
        """A pipe that nobody reads and that is full: the line is dropped at once, so the provider
        timeout starts. Run in a thread with a watchdog, so a block is a red test, not a hang."""
        import threading
        r, w = os.pipe()
        os.set_blocking(w, False)
        try:
            while True:
                os.write(w, b"x" * 4096)
        except BlockingIOError:
            pass
        os.set_blocking(w, True)
        saved, stream = sys.stderr, os.fdopen(w, "w", closefd=False)
        done = threading.Event()

        def call():
            fo_providers.warn(ASK_LINE)
            done.set()
        try:
            sys.stderr = stream
            t = threading.Thread(target=call, daemon=True)
            t.start()
            ok = done.wait(5)
        finally:
            sys.stderr = saved
            os.set_blocking(r, False)
            try:
                while os.read(r, 65536):  # drain, so a blocked writer can end
                    pass
            except BlockingIOError:
                pass
            t.join(5)
            os.close(r)
            os.close(w)
        self.assertTrue(ok, "warn() waited on a full stderr pipe")

    def test_warn_never_waits_when_another_writer_fills_the_pipe(self):
        """Ruling W1: select can say "writable" and a second writer can fill the pipe before the
        write. Here select always says writable and the pipe is full: warn must still return."""
        import select
        import threading
        r, w = os.pipe()
        os.set_blocking(w, False)
        try:
            while True:
                os.write(w, b"x" * 4096)
        except BlockingIOError:
            pass
        os.set_blocking(w, True)
        saved, stream, real = sys.stderr, os.fdopen(w, "w", closefd=False), select.select
        done = threading.Event()

        def call():
            fo_providers.warn(ASK_LINE)
            done.set()
        try:
            sys.stderr = stream
            select.select = lambda rl, wl, xl, t=None: ([], list(wl), [])
            t = threading.Thread(target=call, daemon=True)
            t.start()
            ok = done.wait(5)
        finally:
            select.select = real
            sys.stderr = saved
            os.set_blocking(r, False)
            deadline = time.monotonic() + 5
            got = b""
            while time.monotonic() < deadline and not got.endswith((ASK_LINE + "\n").encode()):
                try:
                    got += os.read(r, 65536)  # drain, so the late write can end
                except BlockingIOError:
                    time.sleep(0.01)
            t.join(5)
            os.close(r)
            os.close(w)
        self.assertTrue(ok, "warn() waited on a pipe that another writer filled")
        self.assertTrue(got.endswith((ASK_LINE + "\n").encode()), "the line was not written after the drain")

    def test_the_warning_thread_takes_no_signal(self):
        """The thread can live on a full pipe while fo_providers.run holds SIGINT and SIGTERM around
        Popen (a mask of the main thread only). A process signal must wait for that mask, not land
        in the thread. SIGUSR1 stands in for SIGINT. A child process: the test process has other
        threads (the telemetry sink) that would take the signal."""
        script = """
import os, signal, sys, time
sys.path.insert(0, sys.argv[1])
import fo_policy
r, w = os.pipe()
os.set_blocking(w, False)
try:
    while True:
        os.write(w, b"x" * 4096)
except BlockingIOError:
    pass
os.set_blocking(w, True)
got = []
signal.signal(signal.SIGUSR1, lambda *a: got.append(1))
saved = sys.stderr
sys.stderr = os.fdopen(w, "w", closefd=False)
fo_policy.notice("line", wait=False)
sys.stderr = saved
old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGUSR1})
os.kill(os.getpid(), signal.SIGUSR1)
for _ in range(50):
    time.sleep(0.01)
inside = list(got)
signal.pthread_sigmask(signal.SIG_SETMASK, old)
for _ in range(50):
    if got:
        break
    time.sleep(0.01)
print(inside, got, flush=True)
os._exit(0)
"""
        p = subprocess.run([sys.executable, "-I", "-c", script, os.path.join(SKILL, "scripts")],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.stdout.strip(), "[] [1]", p.stdout + p.stderr)

    def test_warn_writes_one_line_when_stderr_can_take_it(self):
        """A pipe: the line comes from a thread that nobody joins, so read it with a deadline."""
        r, w = os.pipe()
        saved = sys.stderr
        try:
            sys.stderr = os.fdopen(w, "w", closefd=False)
            fo_providers.warn(ASK_LINE)
        finally:
            sys.stderr = saved
        os.set_blocking(r, False)
        got, deadline = b"", time.monotonic() + 5
        while time.monotonic() < deadline and not got.endswith(b"\n"):
            try:
                got += os.read(r, 65536)
            except BlockingIOError:
                time.sleep(0.01)
        os.close(w)
        os.close(r)
        self.assertEqual(got, (ASK_LINE + "\n").encode())

    def test_warn_to_a_file_is_written_before_it_returns(self):
        """A regular file cannot be filled by a second writer: the line is there before the call ends,
        so the order tests (stderr in a file) need no wait."""
        from unittest import mock
        import fo_policy
        with tempfile.TemporaryFile() as f, mock.patch.object(fo_policy.threading, "Thread") as thread:
            saved = sys.stderr
            try:
                sys.stderr = os.fdopen(f.fileno(), "w", closefd=False)
                fo_providers.warn(ASK_LINE)
                f.seek(0)
                self.assertEqual(f.read(), (ASK_LINE + "\n").encode())
            finally:
                sys.stderr = saved
        thread.assert_not_called()

    def test_roster_warning_uses_the_tier_only(self):
        self.assertIsNone(fo_providers.roster_warning("codex", "frontier"))
        self.assertIsNone(fo_providers.roster_warning("codex", "default"))
        self.assertEqual(fo_providers.roster_warning("codex", "other"), ASK_LINE)
        self.assertEqual(fo_providers.roster_warning("codex", "other", 2),
                         ASK_LINE.replace("for codex could", "for reviewer 2 (codex) could")
                         .replace("the ask goes on", "the review goes on"))
        self.assertEqual(fo_telemetry.ask_tier_value("codex", "gpt-x"), "other")


class ReviewWarning(unittest.TestCase):
    @staticmethod
    def line(n: int, vendor: str) -> str:
        return fo_providers.roster_warning(vendor, "other", n)

    def test_review_one_line_per_off_roster_reviewer(self):
        with Box() as box:
            p, err = box.fo_err_file("review", "--reviewers", "codex:m1,codex:gpt-6.1-sol,codex:m2", "--prompt", "x")
            self.assertEqual(p.returncode, 0, err)
            self.assertEqual(err.splitlines(), ["profile frontier advises 2 reviewers; 3 are listed; all 3 run",
                                                self.line(1, "codex"), self.line(3, "codex")])
            self.assertEqual(len(box.ran("codex")), 3, "a reviewer did not run")
            self.assertNotIn("m1", err)
            self.assertNotIn("m2", err)
            # Both lines were on the parent's stderr before any reviewer started.
            seen = box.at_start("codex")
            self.assertEqual(len(seen), 3)
            for text in seen:
                self.assertEqual(warnings(text), [self.line(1, "codex"), self.line(3, "codex")])

    def test_review_notice_order(self):
        with Box() as box:
            p, err = box.fo_err_file("review", "--reviewers", "codex:m1,claude:m2", "--prompt", "x",
                                     "--profile", "cheap")
            self.assertEqual(p.returncode, 0, err)
            self.assertEqual(err.splitlines(), [
                "profile cheap advises 1 reviewer (2 when stakes >= 0.80); 2 are listed; all 2 run",
                "effort medium is not passed to claude (cli): no effort flag exists for that CLI, so it uses its "
                "own default",
                self.line(1, "codex"), self.line(2, "claude")])
            self.assertEqual(len(box.ran("codex")) + len(box.ran("claude")), 2)
            for cli in ("codex", "claude"):
                self.assertEqual([warnings(t) for t in box.at_start(cli)], [[self.line(1, "codex"),
                                                                             self.line(2, "claude")]])
            # A round above the cap: the STOP text only.
            p = box.fo("review", "--reviewers", "codex:m1,claude:m2", "--prompt", "x", "--profile", "cheap",
                       "--round", "4")
            self.assertEqual(p.returncode, 1)
            self.assertNotIn("warning:", p.stderr)
            self.assertEqual(len(p.stderr.splitlines()), 1, p.stderr)
            self.assertTrue(p.stderr.startswith("STOP"), p.stderr)
            self.assertEqual(len(box.ran("codex")) + len(box.ran("claude")), 2)

    def test_review_refusal_prints_no_warning(self):
        with Box() as box:
            p = box.fo("review", "--reviewers", "codex:m1", "--prompt", "x", "--cwd", "missing")
            self.assertEqual(p.returncode, 1)
            self.assertEqual(p.stderr.splitlines(), ["review refused: --cwd missing is not an existing folder"])
            # The answers folder is refused after the notices: the warning must not come first.
            state = os.path.join(box.home, ".local", "state")
            os.makedirs(os.path.dirname(state))
            with open(state, "w") as f:
                f.write("not a folder")
            p = box.fo("review", "--reviewers", "codex:m1", "--prompt", "x")
            self.assertEqual(p.returncode, 1)
            self.assertEqual(len(p.stderr.splitlines()), 1, p.stderr)
            self.assertTrue(p.stderr.startswith("review refused: cannot use the answers folder"), p.stderr)
            self.assertEqual(box.ran("codex"), [])

    def test_review_json_stdout_is_unchanged(self):
        with Box() as box:
            p = box.fo("review", "--reviewers", "codex:m1,codex:gpt-6.1-sol", "--prompt", "x", "--json")
            self.assertEqual(p.returncode, 0, p.stderr)
            data = json.loads(p.stdout)
            self.assertEqual(sorted(data), ["all_ok", "reviewers", "sum_seconds", "wall_seconds"])
            self.assertEqual([r["model"] for r in data["reviewers"]], ["m1", "gpt-6.1-sol"])
            self.assertEqual(warnings(p.stderr), [self.line(1, "codex")])

    def test_review_closed_stderr_does_not_change_the_result(self):
        with Box() as box:
            argv = [sys.executable, "-I", FO, "review", "--reviewers", "codex:m1", "--prompt", "x", "--json"]
            p = subprocess.run(argv, cwd=box.home, env=box.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               preexec_fn=lambda: os.close(2), timeout=120)
            self.assertEqual(p.returncode, 0)
            self.assertTrue(json.loads(p.stdout)["all_ok"])
            r, w = os.pipe()
            os.close(r)
            try:
                p = subprocess.run(argv, cwd=box.home, env=box.env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=w, timeout=120)
            finally:
                os.close(w)
            self.assertEqual(p.returncode, 0)
            self.assertTrue(json.loads(p.stdout)["all_ok"])


class Docs(unittest.TestCase):
    def test_help_and_docs_state_the_rule(self):
        for cmd, call in (("ask", "the ask"), ("review", "the review")):
            p = subprocess.run([sys.executable, "-I", FO, cmd, "--help"], capture_output=True, text=True, timeout=60)
            self.assertIn(f"an id that the shipped roster does not list: one warning, then {call}", p.stdout)
        flat = " ".join(read_text(os.path.join(SKILL, "references", "providers.md")).split())
        self.assertIn("The rule is the rule of the telemetry tier `other`", flat)
        self.assertIn("The line names the vendor, never the model text.", flat)
        self.assertIn("just before the first reviewer starts", flat)
        self.assertIn("The line names the vendor, not the model.",
                      " ".join(read_text(os.path.join(ROOT, "docs", "providers.md")).split()))
        ledger = " ".join(read_text(os.path.join(SKILL, "references", "ledger.md")).split())
        self.assertIn("`add` refuses a kind outside the list, also with `--force`", ledger)
        self.assertIn("Do not write a lesson file by hand", ledger)


if __name__ == "__main__":
    unittest.main()
