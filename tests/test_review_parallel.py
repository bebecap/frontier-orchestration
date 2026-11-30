"""fo.py review: several blind reviewers at the same time, with fake vendor CLIs only."""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from helpers import FO, clean_env, read_text

import fo_policy
import fo_review

SLEEP_S = 1.5

# The fake codex records every start, the prompt it got on stdin and the mode of each review
# prompt file in TMPDIR. Its model id picks the behavior: fail* exits 1, hang* runs until stopped,
# anything else marks its start, sleeps SLEEP_S and writes an answer to its -o file. A pair* model
# first waits (up to 20 s) until two pair* reviewers have started, and records how many it saw:
# only reviewers that run at the same time can see each other.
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
for f in "$TMPDIR"/fo-review-*; do
  [ -e "$f" ] && { stat -c %a "$f" 2>/dev/null || stat -f %Lp "$f"; }
done > "$MARKS/$m.mode"
case "$m" in
  fail*) echo "fake failure" >&2; exit 1;;
  hang*) echo "$$ $PPID" > "$MARKS/$m.pids"; while :; do sleep 1; done;;
esac
touch "$MARKS/$m.start"
case "$m" in pair*)
  i=0
  while [ "$(ls "$MARKS" | grep -c '^pair.*[.]start$')" -lt 2 ] && [ $i -lt 200 ]; do sleep 0.1; i=$((i+1)); done
  ls "$MARKS" | grep -c '^pair.*[.]start$' > "$MARKS/$m.seen";;
esac
sleep SLEEP
echo "REVIEW $m" > "$out"
'''.replace("SLEEP", str(SLEEP_S))

AGY = r'''#!/bin/sh
echo "$*" >> "$MARKS/ran"
sleep SLEEP
echo "AGY REVIEW"
'''.replace("SLEEP", str(SLEEP_S))


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class Box:
    """A temp HOME with fake codex and agy, a marks folder and a private TMPDIR."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = self.tmp.name
        self.home, self.bin, self.marks, self.tmpdir = (os.path.join(base, n) for n in ("home", "bin", "marks", "t"))
        for p in (self.home, self.bin, self.marks, self.tmpdir):
            os.makedirs(p)
        for fname, body in (("codex", CODEX), ("agy", AGY)):
            path = os.path.join(self.bin, fname)
            with open(path, "w", encoding="utf-8") as f:
                f.write(body)
            os.chmod(path, stat.S_IRWXU)
        self.env = clean_env(self.home, PATH=f"{self.bin}:/usr/bin:/bin", MARKS=self.marks, TMPDIR=self.tmpdir,
                             FO_JEV_BACKEND="off")
        self.asks = os.path.join(self.home, ".local", "state", "frontier-orchestration", "asks")

    def run(self, *args, stdin: str = "") -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", FO, "review", *args], capture_output=True, text=True,
                              cwd=self.home, env=self.env, input=stdin, timeout=120)

    def ran(self) -> bool:
        return os.path.exists(os.path.join(self.marks, "ran"))

    def close(self):
        self.tmp.cleanup()


class ReviewParallel(unittest.TestCase):
    def setUp(self):
        self.box = Box()

    def tearDown(self):
        self.box.close()

    def test_reviewers_run_at_the_same_time(self):
        t0 = time.monotonic()
        p = self.box.run("--reviewers", "codex:pair1,codex:pair2", "--prompt", "review this", "--json")
        elapsed = time.monotonic() - t0
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        r = json.loads(p.stdout)
        self.assertTrue(all(x["seconds"] >= SLEEP_S for x in r["reviewers"]), r)
        self.assertGreaterEqual(r["sum_seconds"], 2 * SLEEP_S)
        # One after the other would take at least the sum; at the same time, about one reviewer.
        self.assertLess(r["wall_seconds"], r["sum_seconds"] - 0.5 * SLEEP_S, r)
        self.assertLess(elapsed, r["sum_seconds"], r)
        # Proof without a clock: each reviewer saw the other one start while it still ran.
        for m in ("pair1", "pair2"):
            self.assertEqual(read_text(os.path.join(self.box.marks, f"{m}.seen")).strip(), "2", m)

    def test_every_reviewer_gets_the_same_prompt(self):
        with open(os.path.join(self.box.home, "packet.md"), "w", encoding="utf-8") as f:
            f.write("the packet\nline two\n")
        p = self.box.run("--reviewers", "codex:m1,codex:m2", "--prompt-file", "packet.md")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        a = read_text(os.path.join(self.box.marks, "m1.stdin"))
        b = read_text(os.path.join(self.box.marks, "m2.stdin"))
        # The severity scale and the label block (fo.py review --labels, the default) go after the packet.
        self.assertEqual(a, "the packet\nline two\n\n" + fo_policy.SEVERITY_BLOCK + "\n\n" + fo_policy.LABELS_BLOCK + "\n")
        self.assertEqual(a, b)
        p = self.box.run("--reviewers", "codex:m3", "--prompt-file", "packet.md", "--no-labels")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(read_text(os.path.join(self.box.marks, "m3.stdin")), "the packet\nline two\n")

    def test_status_is_per_reviewer(self):
        p = self.box.run("--reviewers", "codex:good,codex:fail1", "--prompt", "x")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        lines = p.stdout.splitlines()
        self.assertEqual(len(lines), 4, p.stdout)
        self.assertRegex(lines[0], r"^codex \(good\): ok in [0-9.]+ s -> .+\.md$")
        self.assertRegex(lines[1], r"^codex \(fail1\): failed in [0-9.]+ s -> .+\.md$")
        self.assertRegex(lines[2], r"^wall clock [0-9.]+ s; sum of reviewers [0-9.]+ s$")
        self.assertEqual(lines[3], "no verdict from: codex (fail1). Run them again; a missing review is not an approval.")
        self.assertIn("fake failure", p.stderr)

    def test_all_ok_prints_no_missing_line(self):
        p = self.box.run("--reviewers", "codex:m1", "--prompt", "x")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("no verdict", p.stdout)
        self.assertEqual(len(p.stdout.splitlines()), 2, p.stdout)

    def test_refusals_start_no_child(self):
        missing = os.path.join(self.box.home, "nope")
        cases = [
            ["--reviewers", "codex,nope", "--prompt", "x"],
            ["--reviewers", "", "--prompt", "x"],
            ["--reviewers", " , ", "--prompt", "x"],
            ["--reviewers", "codex:a,codex:b,codex:c,codex:d,gemini", "--prompt", "x"],
            ["--reviewers", "codex,codex", "--prompt", "x"],
            ["--reviewers", "codex:m1,codex:m1", "--prompt", "x"],
            ["--reviewers", "codex:-rf", "--prompt", "x"],
            ["--reviewers", "codex:a b", "--prompt", "x"],
            ["--reviewers", "codex:a;b", "--prompt", "x"],
            ["--reviewers", "codex:", "--prompt", "x"],
            ["--reviewers", "codex", "--prompt", "x", "--effort", "--high"],
            ["--reviewers", "codex", "--prompt", "x", "--cwd", missing],
            ["--reviewers", "codex", "--prompt", "x", "--timeout", "0"],
            ["--reviewers", "codex", "--prompt", "x", "--timeout", "soon"],
            ["--reviewers", "codex", "--prompt", "   "],
            ["--reviewers", "codex", "--prompt-file", "missing.md"],
            ["--prompt", "x"],
            ["--reviewers", "codex", "--prompt", "x", "--model", "m1"],
            ["--reviewers", "codex", "--prompt"],
        ]
        for args in cases:
            with self.subTest(args=args):
                p = self.box.run(*args)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertTrue(p.stderr.startswith("review refused: "), p.stderr)
                self.assertEqual(p.stdout, "")
                self.assertFalse(self.box.ran(), "a child started")
                self.assertEqual(os.listdir(self.box.tmpdir), [], "a prompt file was written")
                self.assertFalse(os.path.exists(self.box.asks), "the answers folder was made")
        p = self.box.run("--reviewers", "codex", "--prompt", "x", "--cwd", missing)
        self.assertIn(f"review refused: --cwd {missing} is not an existing folder", p.stderr)
        p = self.box.run("--reviewers", "codex", "--prompt", "x", "--timeout", "-3")
        self.assertIn("review refused: --timeout must be a whole number of seconds above 0", p.stderr)
        p = self.box.run("--reviewers", "codex", "--prompt", "")  # one rule for a blank flag value (fo_args)
        self.assertIn("review refused: --prompt needs a value", p.stderr)
        self.assertFalse(self.box.ran())

    def test_two_models_of_one_vendor_write_two_files(self):
        out_dir = os.path.join(self.box.home, "answers")
        p = self.box.run("--reviewers", "codex:m1,codex:m2", "--prompt", "x", "--out-dir", out_dir, "--json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        files = [x["out_file"] for x in json.loads(p.stdout)["reviewers"]]
        self.assertNotEqual(files[0], files[1])
        self.assertEqual(sorted(os.path.join(out_dir, f) for f in os.listdir(out_dir)), sorted(files))
        self.assertEqual(read_text(files[0]).strip(), "REVIEW m1")
        self.assertEqual(read_text(files[1]).strip(), "REVIEW m2")
        for f in files:
            self.assertEqual(os.stat(f).st_mode & 0o777, 0o600)

    def test_default_answers_go_to_the_private_asks_folder(self):
        p = self.box.run("--reviewers", "codex:m1,gemini", "--prompt", "x", "--json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(os.stat(self.box.asks).st_mode & 0o777, 0o700)
        files = [x["out_file"] for x in json.loads(p.stdout)["reviewers"]]
        self.assertEqual(sorted(os.listdir(self.box.asks)), sorted(os.path.basename(f) for f in files))
        self.assertEqual(read_text(files[1]).strip(), "AGY REVIEW")

    def test_prompt_file_is_private_and_removed(self):
        p = self.box.run("--reviewers", "codex:m1,codex:m2", "--prompt", "secret packet")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for m in ("m1", "m2"):
            self.assertEqual(read_text(os.path.join(self.box.marks, f"{m}.mode")).split(), ["600"],
                             "one review prompt file with mode 0600 was there while the CLI ran")
        self.assertEqual(os.listdir(self.box.tmpdir), [], "the temp prompt file was left behind")
        p = self.box.run("--reviewers", "codex:fail1", "--prompt", "secret packet")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(os.listdir(self.box.tmpdir), [], "the temp prompt file was left after a failure")

    def test_prompt_never_on_a_command_line(self):
        p = self.box.run("--reviewers", "codex:m1", "--prompt", "UNIQUE-PROMPT-TEXT")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        asks = read_text(os.path.join(self.box.marks, "ask_args"))
        self.assertIn(" ask codex --prompt-file ", asks, "the fo.py ask command line was not seen")
        self.assertNotIn("UNIQUE-PROMPT-TEXT", asks)
        self.assertNotIn("UNIQUE-PROMPT-TEXT", read_text(os.path.join(self.box.marks, "ran")))

    def test_sigterm_leaves_no_process(self):
        p = subprocess.Popen([sys.executable, "-I", FO, "review", "--reviewers", "codex:hang1,codex:hang2",
                              "--prompt", "x"], cwd=self.box.home, env=self.box.env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        pidfiles = [os.path.join(self.box.marks, f"hang{i}.pids") for i in (1, 2)]
        deadline = time.time() + 30
        while not all(os.path.exists(f) and read_text(f).strip() for f in pidfiles) and time.time() < deadline:
            time.sleep(0.1)
        pids = [int(x) for f in pidfiles for x in read_text(f).split()]
        self.assertEqual(len(pids), 4, "each fake CLI records its own pid and its fo.py ask parent")
        self.assertTrue(all(alive(x) for x in pids))
        p.send_signal(signal.SIGTERM)
        out, errs = p.communicate(timeout=30)
        self.assertNotEqual(p.returncode, 0)
        # A killed CLI can stay a zombie for a moment until init reaps it: wait a bounded time.
        deadline = time.time() + 10
        while any(alive(x) for x in pids) and time.time() < deadline:
            time.sleep(0.1)
        left = [x for x in pids if alive(x)]
        for x in left:  # do not leak processes from a failed run
            os.kill(x, signal.SIGKILL)
        self.assertEqual(left, [], "a reviewer or its vendor CLI outlived SIGTERM")
        self.assertEqual(os.listdir(self.box.tmpdir), [], "the temp prompt file was left after SIGTERM")

    def test_json_shape(self):
        p = self.box.run("--reviewers", "gemini,codex:m1,codex:fail1", "--prompt", "x", "--json")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        r = json.loads(p.stdout)
        self.assertEqual(set(r), {"reviewers", "wall_seconds", "sum_seconds", "all_ok"})
        self.assertIs(r["all_ok"], False)
        self.assertIsInstance(r["wall_seconds"], float)
        self.assertIsInstance(r["sum_seconds"], float)
        rows = r["reviewers"]
        self.assertEqual([(x["vendor"], x["model"]) for x in rows],
                         [("gemini", "default"), ("codex", "m1"), ("codex", "fail1")])
        for x in rows:
            self.assertEqual(set(x), {"vendor", "model", "status", "seconds", "out_file", "exit"})
            self.assertIsInstance(x["exit"], int)
        self.assertEqual([x["status"] for x in rows], ["ok", "ok", "failed"])
        self.assertEqual([x["exit"] for x in rows], [0, 0, 1])
        self.assertAlmostEqual(r["sum_seconds"], sum(x["seconds"] for x in rows), places=1)
        p = self.box.run("--reviewers", "codex:m1", "--prompt", "x", "--json")
        self.assertIs(json.loads(p.stdout)["all_ok"], True)

    def test_child_without_json_is_failed(self):
        # A codex reviewer whose vendor is turned off: the ask child refuses and prints no JSON.
        cfg = os.path.join(self.box.home, ".config", "frontier-orchestration")
        os.makedirs(cfg)
        with open(os.path.join(cfg, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"providers": {"codex": {"enabled": False}}}, f)
        p = self.box.run("--reviewers", "codex:m1,gemini", "--prompt", "x", "--json")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        rows = json.loads(p.stdout)["reviewers"]
        self.assertEqual([x["status"] for x in rows], ["failed", "ok"])
        self.assertIn("codex is disabled", p.stderr)


class _Done:
    def __init__(self, code):
        self.returncode = code


class ChildResult(unittest.TestCase):
    """A child's own JSON is the only source of its status; anything else is no verdict."""

    def kid(self, stdout: bytes, code: int) -> dict:
        out, errf = tempfile.TemporaryFile(), tempfile.TemporaryFile()
        out.write(stdout)
        self.addCleanup(out.close)
        self.addCleanup(errf.close)
        return {"proc": _Done(code), "stdout": out, "stderr": errf, "t0": 0.0, "t1": 1.0}

    def test_no_valid_json_is_failed_even_with_exit_0(self):
        for raw in (b"", b"codex via cli (m1): ok in 1 s -> x", b"[1, 2]", b'{"status": "approved"}'):
            with self.subTest(raw=raw):
                row, _ = fo_review.result(self.kid(raw, 0), "codex", "m1", "/planned.md")
                self.assertEqual(row["status"], "failed")
                self.assertEqual(row["out_file"], "/planned.md")

    def test_ok_needs_exit_0(self):
        good = json.dumps({"status": "ok", "out_file": "/a.md", "model": "m1"}).encode()
        self.assertEqual(fo_review.result(self.kid(good, 0), "codex", "m1", "/p.md")[0]["status"], "ok")
        self.assertEqual(fo_review.result(self.kid(good, 1), "codex", "m1", "/p.md")[0]["status"], "failed")


if __name__ == "__main__":
    unittest.main()
