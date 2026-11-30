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

The review policy (fo_policy) sets the default timeout and effort, checks --round against the
round cap before any child starts, and adds its fixed blocks to the prompt, in one order: the
known residue (--residue FILE), the fix-round scope (--scope fix), then the severity scale and the
finding label block (--labels, the default). The driver picks the blocks with flags; nothing reads
the answer differently. Without --run, --round N is the driver's own count. With --run RUN, the cap
checks K (fo_lessons.cap_round, read only, no lock): the fix rounds of that run note before round N
plus 1 when the note proves them, else N. A snapshot, so record every row of the earlier rounds
first; run-round checks again under the lock.
It never drops a reviewer that the caller listed: it only advises a count on stderr. A reviewer
model that the shipped roster does not list (the tier rule that fo.py passes in) gets one warning
line, after the last refusal and before the first child starts (to a pipe or a terminal, from a
thread that nobody waits for: fo_policy.notice); it changes nothing else.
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

import fo_args
import fo_config
import fo_lessons
import fo_policy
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
RESIDUE_MAX_BYTES = 8192
VALUE_FLAGS = ("--reviewers", "--prompt-file", "--prompt", "--cwd", "--effort", "--timeout", "--out-dir",
               "--profile", "--round", "--over-cap", "--run", "--scope", "--residue")
BOOL_FLAGS = ("--json", "--labels", "--no-labels")


class Refused(Exception):
    """A usage problem found before any child starts."""


class Stop(Refused):
    """A round above the round cap: the STOP text is the whole message (no "review refused:")."""


def err(msg: str) -> None:
    print(msg, file=sys.stderr)


def parse_args(args: list) -> dict:
    """The flags (fo_args: the one rule for a flag value). An unknown word is never echoed."""
    try:
        opts, _ = fo_args.parse(args, VALUE_FLAGS, BOOL_FLAGS, command="review", positionals=False)
    except fo_args.ArgError as e:
        raise Refused(str(e))
    return {**{f: False for f in BOOL_FLAGS}, **opts}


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


def read_residue(path: str) -> str:
    """The text of --residue FILE. The same bounded read as an answer file: at most the limit plus
    one byte, binary, and the size check before the decode. A line with a label word is refused: a
    reviewer that repeats it would write a label line (an echoed verdict line alone can approve).
    A NUL byte is refused: the prompt goes into one command-line argument for some vendor CLIs."""
    try:
        with open(path, "rb") as f:
            raw = f.read(RESIDUE_MAX_BYTES + 1)
    except OSError as e:
        raise Refused(f"cannot read --residue {path}: {e.strerror or type(e).__name__}")
    if len(raw) > RESIDUE_MAX_BYTES:
        raise Refused(f"--residue {path} is larger than {RESIDUE_MAX_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused(f"cannot read --residue {path}: not UTF-8 text")
    if "\x00" in text:  # a NUL byte cannot go into a command-line argument (the agy transport)
        raise Refused(f"--residue {path} has a NUL byte")
    if not text.strip():
        raise Refused(f"--residue {path} is empty")
    for n, line in enumerate(text.splitlines(), 1):  # the lines that triage reads
        if any(w in line for w in fo_policy.LABEL_WORDS):
            raise Refused(f"--residue {path} line {n} has FINDING or VERDICT in upper case: a reviewer that "
                          "repeats it would write a label line")
    return text


def policy_checks(opts: dict, plan: dict, cfg: dict) -> dict:
    """The profile, the round cap and the label flags. Returns the policy in effect. The stderr
    lines it wants go to plan["notices"]; they print only after every check passed."""
    if opts["--labels"] and opts["--no-labels"]:
        raise Refused("--labels and --no-labels cannot both be given")
    plan["labels"] = not opts["--no-labels"]
    plan["scope"] = opts.get("--scope", "full")
    if plan["scope"] not in ("full", "fix"):
        raise Refused("--scope must be full or fix")
    if not plan["labels"] and (opts.get("--residue") is not None or plan["scope"] == "fix"):
        raise Refused("--no-labels sends the prompt unchanged: do not give it with --residue or --scope fix")
    why = fo_policy.flag_profile_problem(opts.get("--profile"))
    if why:
        raise Refused(why)
    n = None
    if opts.get("--round") is not None:
        n = fo_policy.parse_round(opts["--round"])
        if n is None:
            raise Refused(f"--round must be a whole number of 1 or more (at most {fo_policy.MAX_ROUND})")
    reason = opts.get("--over-cap")
    if reason is not None and n is None:
        raise Refused("--over-cap needs --round")
    run = opts.get("--run")
    if run is not None and n is None:
        raise Refused("--run needs --round")
    pol = fo_policy.resolve(cfg, os.environ, opts.get("--profile"))
    plan["notices"] = []
    if n is not None:
        cap, where, count = pol["max_rounds"], fo_policy.round_check(n, pol), ""
        if run is not None:  # the cap checks K: fix rounds + 1 when the note proves them, else N
            k, why = ledger_cap_round(run, n, cfg)
            where, count = fo_policy.round_check(k, pol), fo_policy.count_text(n, run, k, why, cap)
            plan["notices"].append(count)
        if where == "over" and reason is None:
            raise Stop(fo_policy.stop_text(n, pol) + (" " + count if count else ""))
        if where != "over" and reason is not None:
            raise Refused(f"--over-cap is only for a round above the round cap {cap}")
        if where == "over":
            plan["notices"].append(f"over cap: round {n} is above the round cap {cap}; going on because: "
                                   + " ".join(reason.split())[:200])
        elif where == "last":
            plan["notices"].append(fo_policy.last_round_text(n, pol))
    return pol


def ledger_cap_round(run: str, n: int, cfg: dict) -> tuple:
    """(K, why) of round n in run note RUN of the ledger of this cfg (fo_lessons.cap_round; no
    second config read). Read only: no lock, no write. A bad run id or a note that does not exist
    is a refusal; a note that proves nothing gives K = n."""
    root, log = fo_config.ledger_paths(cfg)  # a ConfigError goes to fo.py: config error
    fo_lessons.configure(root, log)
    try:
        return fo_lessons.cap_round_of(run, n)
    except fo_lessons.InputRefused as e:  # a SystemExit: give it the review refusal form
        raise Refused(str(e)) from None


def check(opts: dict, cfg: dict | None = None) -> dict:
    """Every usage check, before a file is written or a child starts."""
    plan = {"reviewers": parse_reviewers(opts.get("--reviewers"))}
    cfg = cfg if cfg is not None else fo_config.load()
    pol = policy_checks(opts, plan, cfg)
    knobs = pol["knobs"]
    n_two, n_high = knobs["reviewers_two"], knobs["reviewers_two_high"]
    if len(plan["reviewers"]) > n_two:  # advice only: every listed reviewer runs
        high = f" ({n_high} when stakes >= {fo_policy.HIGH_STAKES:.2f})" if n_high != n_two else ""
        k = len(plan["reviewers"])
        plan["notices"].append(f"profile {pol['profile']} advises {fo_policy.plural(n_two, 'reviewer')}{high}; "
                               f"{k} are listed; all {k} run")
    effort = opts.get("--effort")
    if effort is None:
        effort = knobs["effort_cap"]  # None for frontier: no effort flag, as before profiles
    if effort is not None and not SAFE_VALUE.fullmatch(effort):
        raise Refused("--effort may have only letters, digits, '.', '-' and '_', and must not start with '-'")
    plan["effort"] = effort
    if effort is not None:  # say which reviewers get no effort flag: never pretend that it applies
        deaf = fo_providers.effort_ignored(cfg, plan["reviewers"])
        if deaf:
            plan["notices"].append(f"effort {effort} is not passed to {', '.join(deaf)}: no effort flag "
                                   "exists for that CLI, so it uses its own default")
    cwd = opts.get("--cwd")
    if cwd is not None and not os.path.isdir(cwd):  # the same rule and words as fo.py ask
        raise Refused(f"--cwd {cwd} is not an existing folder")
    plan["cwd"] = os.path.abspath(cwd) if cwd is not None else None  # absolute: never read as a flag
    try:
        timeout = int(opts.get("--timeout", knobs["review_timeout_s"]))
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
    prompt = read_prompt(opts)
    blocks = []  # the one order: residue, fix scope, severity, labels (the labels block stays last)
    if opts.get("--residue") is not None:
        blocks.append(fo_policy.RESIDUE_HEAD + "\n" + read_residue(opts["--residue"]).rstrip("\n"))
    if plan["scope"] == "fix":
        blocks.append(fo_policy.SCOPE_FIX_BLOCK)
    if plan["labels"]:
        blocks += [fo_policy.SEVERITY_BLOCK, fo_policy.LABELS_BLOCK]
    if blocks:
        prompt = prompt.rstrip("\n") + "\n\n" + "\n\n".join(blocks) + "\n"
    plan["prompt"] = prompt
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


def run(args: list, entry: str, stats: dict | None = None, *, cfg: dict | None = None, tier_of=None) -> int:
    """Run the review. When every reviewer ended, put rows and wall into stats (for the parent's
    telemetry). A refusal, a stop, or a reviewer that refused its answer path leaves stats empty.
    cfg: the config in effect (default: fo_config.load()). tier_of(vendor, model): the roster tier
    rule (fo.py passes fo_telemetry.ask_tier_value; this module does not import telemetry). A
    reviewer whose model has the tier `other` gets one warning line before the first child starts
    (fo_providers.warn: never waited on)."""
    try:
        opts = parse_args(args)
        plan = check(opts, cfg)
    except Stop as e:  # a round above the cap: no child starts, no event
        err(str(e))
        return 1
    except Refused as e:
        err(f"review refused: {e}")
        return 1
    warnings = [w for w in (fo_providers.roster_warning(v, tier_of(v, m), i)  # classified once
                            for i, (v, m) in enumerate(plan["reviewers"], 1)) if w] if tier_of else []
    for line in plan["notices"]:  # best effort: an error from stderr never changes the result
        fo_policy.notice(line)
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
        if warnings:  # after the last refusal; one write, never waited on; a broken stderr changes nothing
            fo_providers.warn("\n".join(warnings))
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
