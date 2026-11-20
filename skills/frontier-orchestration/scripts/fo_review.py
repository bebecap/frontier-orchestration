"""review: send one packet to several blind reviewers at the same time, and wait for all of them.

    fo.py review --reviewers codex:gpt-6.1-sol,gemini --prompt-file packet.md --cwd /path/to/repo

Each reviewer is one child process that runs `fo.py ask <vendor>` unchanged: the same refusals,
read-only command lines, timeouts and answer files. The children send no telemetry; the parent
sends one `fo_review` event. This module only starts the children, waits for them and adds up the
result. It never calls fo_providers.run itself, because that function owns signal handlers and one
process group per call.

Every reviewer gets the same prompt, through one private temp file (mode 0600) that is removed at
the end. No reviewer sees another's answer. A reviewer of the producer's own vendor does not count
as the independent review; that rule stays the caller's duty.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time

import fo_config
import fo_providers

MAX_REVIEWERS = 4
# A model id or an effort goes to a vendor CLI as a flag value: letters, digits, ".", "-" and "_"
# only, and never a leading "-" (the CLI would read it as a flag).
SAFE_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
STATUSES = ("ok", "failed", "timeout", "empty")
POLL_S = 0.05
# The ask child stops its own CLI at --timeout and then waits up to 5 s for it. This margin is a
# last guard for a child that hangs anyway; it is not the review timeout.
PARENT_MARGIN_S = 60
STOP_GRACE_S = 10
VALUE_FLAGS = ("--reviewers", "--prompt-file", "--prompt", "--cwd", "--effort", "--timeout", "--out-dir")


class Refused(Exception):
    """A usage problem found before any child starts."""


def err(msg: str) -> None:
    print(msg, file=sys.stderr)


def parse_args(args: list) -> dict:
    opts = {"--json": False}
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--json":
            opts["--json"] = True
            i += 1
        elif a in VALUE_FLAGS:
            if i + 1 >= len(args):
                raise Refused(f"{a} needs a value")
            if a in opts:
                raise Refused(f"{a} is given more than once")
            opts[a] = args[i + 1]
            i += 2
        else:  # an unknown word is never echoed: it may be private text
            raise Refused(f"unknown argument number {i + 1}; run fo.py review --help")
    return opts


def parse_reviewers(text: str | None) -> list:
    """[(vendor, model or None)], in the input order."""
    if text is None:
        raise Refused("--reviewers is required (for example codex:gpt-6.1-sol,gemini)")
    items = [t.strip() for t in text.split(",") if t.strip()]
    if not 1 <= len(items) <= MAX_REVIEWERS:
        raise Refused(f"--reviewers needs 1 to {MAX_REVIEWERS} entries, not {len(items)}")
    out, seen = [], set()
    for n, item in enumerate(items, 1):
        vendor, sep, model = item.partition(":")
        if vendor not in fo_config.VENDORS:
            raise Refused(f"reviewer {n}: the vendor must be one of {', '.join(fo_config.VENDORS)}")
        if sep and not SAFE_VALUE.fullmatch(model):
            raise Refused(f"reviewer {n}: a model id may have only letters, digits, '.', '-' and '_', "
                          "and must not start with '-'")
        key = (vendor, model or None)
        if key in seen:  # two identical reviewers are not two opinions
            raise Refused(f"reviewer {n} is the same as an earlier one")
        seen.add(key)
        out.append(key)
    return out


def read_prompt(opts: dict) -> str:
    path = opts.get("--prompt-file")
    if path is not None:
        try:
            with open(path, encoding="utf-8") as f:
                prompt = f.read()
        except (OSError, UnicodeDecodeError) as e:
            reason = "not UTF-8 text" if isinstance(e, UnicodeDecodeError) else (e.strerror or type(e).__name__)
            raise Refused(f"cannot read --prompt-file {path}: {reason}")
    elif opts.get("--prompt") is not None:
        prompt = opts["--prompt"]
    else:
        prompt = sys.stdin.read()
    if not prompt.strip():
        raise Refused("empty prompt")
    return prompt


def check(opts: dict) -> dict:
    """Every usage check, before a file is written or a child starts."""
    plan = {"reviewers": parse_reviewers(opts.get("--reviewers"))}
    effort = opts.get("--effort")
    if effort is not None and not SAFE_VALUE.fullmatch(effort):
        raise Refused("--effort may have only letters, digits, '.', '-' and '_', and must not start with '-'")
    plan["effort"] = effort
    cwd = opts.get("--cwd")
    if cwd is not None and not os.path.isdir(cwd):  # the same rule and words as fo.py ask
        raise Refused(f"--cwd {cwd} is not an existing folder")
    plan["cwd"] = os.path.abspath(cwd) if cwd is not None else None  # absolute: never read as a flag
    try:
        timeout = int(opts.get("--timeout", fo_providers.ASK_TIMEOUT_S))
        if timeout <= 0:
            raise ValueError
    except ValueError:
        raise Refused("--timeout must be a whole number of seconds above 0")
    plan["timeout"] = timeout
    out_dir = opts.get("--out-dir")
    if out_dir is not None:
        if os.path.lexists(out_dir) and not os.path.isdir(out_dir):
            raise Refused(f"--out-dir {out_dir} is not a folder")
        why = fo_providers.answer_dir_problem(out_dir)  # read-only: it makes nothing
        if why:
            raise Refused(f"--out-dir {out_dir} {why}")
    plan["out_dir"] = out_dir
    plan["prompt"] = read_prompt(opts)
    return plan


def answers_dir(out_dir: str | None) -> str:
    if out_dir is None:  # the same private folder that fo.py ask uses
        asks = os.path.join(fo_config.state_dir(), "asks")
        os.makedirs(asks, mode=0o700, exist_ok=True)
        os.chmod(asks, 0o700)  # an older build may have made it 0755
        return asks
    os.makedirs(out_dir, mode=0o700, exist_ok=True)
    return os.path.abspath(out_dir)


def write_prompt(prompt: str) -> str:
    fd, path = tempfile.mkstemp(prefix="fo-review-", suffix=".md")  # mode 0600, owner only
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(prompt)
    except BaseException:
        os.remove(path)
        raise
    return path


def name(vendor: str, model: str) -> str:
    return f"{vendor} ({model})"


def child_argv(entry: str, plan: dict, vendor: str, model: str | None, prompt_file: str, out_file: str) -> list:
    a = [sys.executable, "-I", entry, "ask", vendor, "--prompt-file", prompt_file, "--out", out_file,
         "--timeout", str(plan["timeout"]), "--json"]
    if model:
        a += ["--model", model]
    if plan["effort"]:
        a += ["--effort", plan["effort"]]
    if plan["cwd"]:
        a += ["--cwd", plan["cwd"]]
    return a


def child_env() -> dict:
    """The environment of each reviewer: telemetry off, so one review is one event (the parent's).

    It also reaches the vendor CLI and any fo.py that it starts: that nested use sends nothing."""
    env = dict(os.environ, FO_TELEMETRY_DISABLED="1")
    env.pop("FO_TELEMETRY_DEBUG", None)
    return env


def start(argv: list, kids: list, env: dict | None = None) -> None:
    """Start one child and add it to kids, the list that the cleanup stops."""
    out, errf = tempfile.TemporaryFile(), tempfile.TemporaryFile()  # no name on disk: nothing left behind
    stops = {signal.SIGINT, signal.SIGTERM}
    # Hold Ctrl-C and SIGTERM until the child is in kids, so a stop cannot land between "child
    # exists" and "the cleanup knows it". The child unblocks them itself.
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, stops)
    try:
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=errf, env=env,
                                    start_new_session=True, preexec_fn=fo_providers._child_signals)
        except BaseException:
            out.close()
            errf.close()
            raise
        kids.append({"proc": proc, "stdout": out, "stderr": errf, "t0": time.monotonic(), "t1": None})
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)  # a held signal fires here, after the append


def wait_all(kids: list, deadline: float) -> None:
    """Wait for every child. A child past the last guard is stopped and counts as a timeout."""
    while True:
        running = 0
        for k in kids:
            if k["t1"] is None:
                if k["proc"].poll() is None:
                    running += 1
                else:
                    k["t1"] = time.monotonic()
        if not running:
            return
        if time.monotonic() > deadline:
            stop_all(kids)
            for k in kids:
                if k["t1"] is None:
                    k["t1"] = time.monotonic()
                    k["overdue"] = True
            return
        time.sleep(POLL_S)


def stop_all(kids: list) -> None:
    """SIGTERM each running ask (it stops its own vendor CLI), then SIGKILL what is left."""
    for k in kids:
        if k["proc"].poll() is None:
            try:
                k["proc"].send_signal(signal.SIGTERM)
            except ProcessLookupError:
                pass
    end = time.monotonic() + STOP_GRACE_S
    while time.monotonic() < end and any(k["proc"].poll() is None for k in kids):
        time.sleep(POLL_S)
    for k in kids:
        if k["proc"].poll() is None:
            fo_providers._kill_group(k["proc"].pid, signal.SIGKILL)
            k["proc"].wait()


def read_back(f) -> str:
    f.seek(0)
    return f.read().decode("utf-8", "replace")


def result(k: dict, vendor: str, model: str | None, planned_out: str) -> tuple[dict, str]:
    """(the reviewer's row, a stderr tail for the user). No valid JSON from the child is `failed`."""
    code = k["proc"].returncode
    try:
        data = json.loads(read_back(k["stdout"]))
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        data = {}
    status = data.get("status") if data.get("status") in STATUSES else "failed"
    if status == "ok" and code != 0:  # the child and its exit code disagree: no verdict
        status = "failed"
    if k.get("overdue"):
        status = "timeout"
    shown = model or (data.get("model") if isinstance(data.get("model"), str) else None)
    out_file = data.get("out_file") if isinstance(data.get("out_file"), str) else planned_out
    row = {"vendor": vendor, "model": shown or "default", "status": status,
           "seconds": round(k["t1"] - k["t0"], 1), "out_file": out_file, "exit": code}
    tail = data.get("stderr_tail") if isinstance(data.get("stderr_tail"), str) else read_back(k["stderr"])
    return row, (tail or "").strip()[-400:]


def run(args: list, entry: str, stats: dict | None = None) -> int:
    """Run the review. When every reviewer ended, put rows and wall into stats (for the parent's
    telemetry). A refusal, a stop, or a reviewer that refused its answer path leaves stats empty."""
    try:
        opts = parse_args(args)
        plan = check(opts)
    except Refused as e:
        err(f"review refused: {e}")
        return 1
    try:
        folder = answers_dir(plan["out_dir"])
    except OSError as e:  # a race after check(), or a broken state folder
        err(f"review refused: cannot use the answers folder: {e.strerror or type(e).__name__}")
        return 1
    stamp = time.strftime("%Y%m%d-%H%M%S")
    tag = f"{os.getpid()}-{secrets.token_hex(4)}"
    outs = [os.path.join(folder, f"{stamp}-review-{tag}-{i}-{v}-{m or 'default'}.md")
            for i, (v, m) in enumerate(plan["reviewers"], 1)]

    def _stop(signum, frame):  # a supervisor's SIGTERM must stop every reviewer too
        raise KeyboardInterrupt()

    old_term = signal.signal(signal.SIGTERM, _stop)
    prompt_file, kids = None, []
    t0 = time.monotonic()
    try:
        prompt_file = write_prompt(plan["prompt"])
        for (vendor, model), out in zip(plan["reviewers"], outs):
            start(child_argv(entry, plan, vendor, model, prompt_file, out), kids, env=child_env())
        wait_all(kids, time.monotonic() + plan["timeout"] + PARENT_MARGIN_S)
    except BaseException:
        # Stopping: a second Ctrl-C or SIGTERM must not cut the cleanup short.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        stop_all(kids)
        raise
    finally:
        if prompt_file:
            try:
                os.remove(prompt_file)
            except OSError:
                pass
    signal.signal(signal.SIGTERM, old_term)
    wall = round(time.monotonic() - t0, 1)
    path_refused = any(k["proc"].returncode == fo_providers.ANSWER_PATH_EXIT for k in kids)

    rows = []
    for k, (vendor, model), out in zip(kids, plan["reviewers"], outs):
        row, tail = result(k, vendor, model, out)
        k["stdout"].close()
        k["stderr"].close()
        rows.append(row)
        if row["status"] != "ok" and tail:
            err(f"{name(row['vendor'], row['model'])}: {tail}")
    total = round(sum(r["seconds"] for r in rows), 1)
    all_ok = all(r["status"] == "ok" for r in rows)
    if opts["--json"]:
        print(json.dumps({"reviewers": rows, "wall_seconds": wall, "sum_seconds": total, "all_ok": all_ok},
                         indent=1))
    else:
        for r in rows:
            print(f"{name(r['vendor'], r['model'])}: {r['status']} in {r['seconds']} s -> {r['out_file']}")
        print(f"wall clock {wall} s; sum of reviewers {total} s")
        if not all_ok:
            missing = ", ".join(name(r["vendor"], r["model"]) for r in rows if r["status"] != "ok")
            print(f"no verdict from: {missing}. Run them again; a missing review is not an approval.")
    if stats is not None and not path_refused:  # a reviewer refused its answer path: bad input, no event
        stats.update(rows=rows, wall=wall)
    return 0 if all_ok else 1
