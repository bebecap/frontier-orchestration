#!/usr/bin/env python3
"""fo: the frontier-orchestration command line (stdlib only; run with python3 -I).

    fo.py install                         interactive installer (decision engine, providers, telemetry)
    fo.py setup        [--jev typesafe|openjev|codiv|custom|off] [--jev-url URL] [--jev-model ID]
                       [--providers claude,codex,gemini] [--ledger PATH] [--ledger-log PATH]
                       [--telemetry yes|no] [--upgrade-clis yes|no]
                       [--profile cheap|fast|frontier] [--max-rounds N|default] [--fix-floor F|default]
    fo.py doctor       [--live]           check config, keys, providers, ledger, telemetry
    fo.py providers    [--json]           how to reach each vendor from this host, read-only
    fo.py refresh      [--wait] [--upgrade] [--json] [--ttl-hours N]
    fo.py route        tasks.json | --demo | --check [tasks.json]  [--profile P] [--json]
    fo.py plan         tasks.json [--json]  check the task graph and print the waves that can run together
    fo.py jev ping                        one tiny call to the configured Jev backend
    fo.py eval         [sanity|routing|all] [--backend B] [--repeat N] [--json] [--out PATH]
                       [--min-sanity 0.9] [--min-routing X]
                                          measure the decision engine (exit 0 pass, 1 fail, 2 error)
    fo.py ask          <claude|codex|gemini> [--prompt-file F | --prompt TEXT] [--model M]
                       [--effort E] [--cwd DIR] [--out FILE] [--timeout S] [--json]
                                          one read-only ask through that vendor's own CLI
    fo.py review       --reviewers LIST [--prompt-file F | --prompt TEXT] [--cwd DIR] [--effort E]
                       [--timeout S] [--out-dir DIR] [--profile P] [--round N] [--over-cap REASON]
                       [--scope full|fix] [--residue FILE] [--labels | --no-labels] [--json]
                                          1 to 4 blind read-only reviewers at the same time
    fo.py policy       [--profile P] [--json]
                                          the review policy in effect: profile, round cap, fix floor
    fo.py triage       FILE [FILE ...] [--round N] [--profile P] [--json]
                                          sort labelled reviewer findings: fix now, owner decision, deferred
    fo.py lessons      <init|recall|add|reinforce|contradict|retire|run-new|run-time|run-round|run-close|
                        rounds|lint> ...
    fo.py config       <show|path|get KEY|set KEY VALUE>
    fo.py telemetry    <status|on|off|log>
    fo.py version

Exit codes: 0 ok, 1 failure, 2 a route pick was REJECTED (not an allowed candidate), 3 setup needs answers
or an ask --out path that cannot be used.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:  # -I drops the script dir; add only this plugin's own folder
    sys.path.insert(0, HERE)

import fo_args  # noqa: E402
import fo_config  # noqa: E402
import fo_graph  # noqa: E402
import fo_jev  # noqa: E402
import fo_lessons  # noqa: E402
import fo_policy  # noqa: E402
import fo_providers  # noqa: E402
import fo_refresh  # noqa: E402
import fo_review  # noqa: E402
import fo_route  # noqa: E402
import fo_telemetry  # noqa: E402

ENTRY = os.path.abspath(__file__)


def err(msg: str) -> None:
    print(msg, file=sys.stderr)


def flag(args: list, name: str, default=None):
    if name in args:
        i = args.index(name)
        if i + 1 >= len(args):
            raise SystemExit(f"{name} needs a value")
        return args[i + 1]
    return default


def yes(v: str | None):
    if v is None:
        return None
    low = v.strip().lower()
    if low in ("y", "yes", "true", "1", "on"):
        return True
    if low in ("n", "no", "false", "0", "off"):
        return False
    raise SystemExit(f"expected yes or no, got {v!r}")


# ---------- per-command help ----------
# `fo.py <command> -h` (or --help) prints one of these and exits 0 before the command does any
# work: no config read or write, no network, no subprocess, no telemetry event. Keep each text in
# step with the flags its command really reads.

HELP = {
    "install": """usage: fo.py install
interactive installer: decision engine, providers, telemetry, ledger (needs a terminal)
  -h, --help                show this help and exit""",
    "setup": """usage: fo.py setup [flags]
write the config from flags; prints the questions that still need answers (exit 3)
  --jev B                   typesafe|openjev|codiv|custom|off: the Jev backend
  --jev-url URL             the Jev server base URL
  --jev-model ID            the Jev model id
  --providers LIST          comma list of claude,codex,gemini that this skill may use
  --telemetry yes|no        anonymous usage counts on or off
  --ledger PATH             the learning ledger folder
  --ledger-log PATH         the ledger activity log file
  --upgrade-clis yes|no     let fo.py refresh update the vendor CLIs
  --profile P               cheap|fast|frontier: the review profile (optional; not a question)
  --max-rounds N            the round cap, 1 to 50, or default for the profile's value (optional)
  --fix-floor F             blocker|high|medium|low, or default for the profile's value (optional)
  --non-interactive         never ask in the terminal; print the missing questions
  -h, --help                show this help and exit""",
    "doctor": """usage: fo.py doctor [--live]
check config, keys, providers, ledger and telemetry (exit 1 on a problem)
  --live                    also call Jev once and check each provider CLI sign-in
  -h, --help                show this help and exit""",
    "providers": """usage: fo.py providers [--json]
how to reach each vendor from this host, read-only
  --json                    print the result as JSON
  -h, --help                show this help and exit""",
    "ask": """usage: fo.py ask <claude|codex|gemini> [flags]
one read-only ask through that vendor's own CLI (prompt from stdin when no prompt flag)
exit 0 when the status is ok; 3 when the --out path cannot be used (no CLI starts); else 1
  --prompt-file F           read the prompt from file F
  --prompt TEXT             the prompt text
  --model M                 the model id
  --effort E                the reasoning effort
  --cwd DIR                 the folder the CLI runs in
  --out FILE                write the answer to FILE (default: a private file in the state folder)
  --timeout S               stop the CLI after S seconds (default 1800)
  --json                    print the result as JSON
  -h, --help                show this help and exit""",
    "review": """usage: fo.py review --reviewers LIST [flags]
send the same prompt to 1 to 4 blind reviewers at the same time and wait for all of them
(prompt from stdin when no prompt flag); each reviewer is one read-only fo.py ask
exit 0 only when every reviewer has status ok; else exit 1 (also when --round is above the
round cap and --over-cap is not given: no reviewer starts)
a reviewer of the producer's own vendor does not count as the independent review
  --reviewers LIST          comma list of vendor or vendor:model, for example
                            codex:gpt-6.1-sol,gemini (vendors: claude, codex, gemini)
  --prompt-file F           read the prompt from file F
  --prompt TEXT             the prompt text
  --effort E                the reasoning effort for every reviewer
  --cwd DIR                 the folder each CLI runs in
  --out-dir DIR             write one answer file per reviewer to DIR
                            (default: the private asks folder in the state folder)
  --timeout S               stop each CLI after S seconds (default: the profile's review timeout)
  --profile P               cheap|fast|frontier (default: FO_PROFILE, then the plugin option, then
                            the config, then frontier);
                            sets the default timeout and effort; it never drops a listed reviewer;
                            for a one-off call: a loop sets the profile once (config or FO_PROFILE)
  --round N                 the round number, 1 to 9999; checked against the round cap
  --over-cap REASON         go on with a round above the round cap; REASON is required text
  --scope full|fix          full (default): review the whole change; fix: add a block that
                            limits the review to the fix diff and the closure list in the packet
  --residue FILE            add the text of FILE (UTF-8, at most 8192 bytes) as a block of
                            known residue that is out of scope
  --labels                  add the severity scale and the finding label block (default)
  --no-labels               send the prompt unchanged (not with --residue or --scope fix)
  --json                    print the result as JSON
  -h, --help                show this help and exit""",
    "route": """usage: fo.py route <tasks.json | --demo | --check [tasks.json]> [--profile P] [--json]
pick a model for each task
exit 1 when the route fails and gives no decision (for example, the independence rule leaves
no candidate); exit 2 when it gives a REJECT decision (the judge picked a model that is not an
allowed candidate); else exit 0
  tasks.json                the task file to route
  --demo                    route the built-in demo tasks
  --check [tasks.json]      check the roster and the task file; no routing
  --profile P               cheap|fast|frontier: cap the model tier and the effort after the
                            independence filter (default: FO_PROFILE, then the plugin option, then
                            the config, then frontier);
                            for a one-off call: a loop sets the profile once (config or FO_PROFILE)
  --json                    print the decisions as JSON
  -h, --help                show this help and exit""",
    "policy": """usage: fo.py policy [--profile P] [--json]
print the review policy in effect: the profile and where it came from (flag, env, plugin
option, config or default), every knob, the round cap, the fix floor and the fix order; read only, no network
exit 0; exit 1 on a bad flag or a config error
  --profile P               cheap|fast|frontier: show this profile instead of the one in effect
  --json                    print the policy as JSON
  -h, --help                show this help and exit""",
    "triage": """usage: fo.py triage FILE [FILE ...] [--round N] [--profile P] [--json]
read 1 to 16 reviewer answer files and parse only their exact label lines (the lines of
str.splitlines()), after only the white space at the ends of a line is removed (fo.py review
--labels asks for them; fo.py ask does not, so review with fo.py review, also with one reviewer):
  FINDING | blocker|high|medium|low | introduced|pre-existing | <file>:<digits> | <title>
  VERDICT | approve      or      VERDICT | request_changes
merge the same file:line and origin, and print three lists: fix now, owner decision (pre-existing
blocker or high) and deferred. A pre-existing finding is never in fix now. Fails closed: any other
line with FINDING or VERDICT in upper case is label-like (also in Markdown: a table, a list
marker, bold, a quote); an answer with label-like lines gives one unlabelled fix now item and the
verdict request_changes. An answer with the verdict request_changes (also one with no exact
VERDICT line) always gives at least one fix now item. Prose is never parsed; read only, no network
exit 0 when every file was read; else exit 1
  FILE                      a reviewer answer file (the reviewer label is its name without .md)
  --round N                 the round number: on the round cap the fix floor is at least high
  --profile P               cheap|fast|frontier (default: FO_PROFILE, then the plugin option, then
                            the config, then frontier);
                            for a one-off call: a loop sets the profile once (config or FO_PROFILE)
  --json                    print the lists as JSON
  -h, --help                show this help and exit""",
    "plan": """usage: fo.py plan <tasks.json> [--json]
check the task graph (kind, depends_on, writes, verify, heavy) and print it as waves
a wave holds tasks that can run at the same time; this runs nothing and measures no speed gain
exit 1 when the file has a problem or no file is given; else exit 0
  tasks.json                the task file to plan
  --json                    print the waves, the summary and the tasks as JSON
  -h, --help                show this help and exit""",
    "eval": """usage: fo.py eval [sanity|routing|all] [flags]
measure the decision engine (exit 0 pass, 1 fail, 2 error)
  --backend B               off|typesafe|openjev|codiv|custom
  --repeat N                run each case N times (1 to 10)
  --json                    print the report as JSON
  --out PATH                also write the JSON report to PATH
  --min-sanity X            lowest sanity accuracy that passes, 0 to 1 (default 0.9)
  --min-routing X           lowest routing accuracy that passes, 0 to 1
  -h, --help                show this help and exit""",
    "refresh": """usage: fo.py refresh [flags]
print the last model snapshot; start one background refresh when it is stale
  --wait                    refresh now, in the foreground, then print
  --upgrade                 also update the vendor CLIs (default: config refresh.upgrade_clis)
  --no-upgrade              do not update the vendor CLIs
  --json                    print the snapshot as JSON
  --ttl-hours N             the stale limit in hours (default: config refresh.ttl_hours, 24)
  --worker                  internal: the background worker itself
  -h, --help                show this help and exit""",
    "config": """usage: fo.py config <show|path|get KEY|set KEY VALUE>
  show                      print the config in effect and the resolved folders (default)
  path                      print the config file path
  get KEY                   print one value (dotted key, for example jev.backend)
  set KEY VALUE             write one value to the config file
  -h, --help                show this help and exit""",
    "jev": """usage: fo.py jev ping
  ping                      one tiny call to the configured Jev backend
  -h, --help                show this help and exit""",
    "lessons": """usage: fo.py lessons <command> [flags]
  init                      set up the ledger folder
  recall     [--tags a,b] [--kind k] [--all] [--limit N]
  add        --slug s --rule R --why W --kind k --tags a,b --run RUN --evidence E
             [--source PATH] [--apply A] [--force]
  reinforce  ID --run RUN --evidence E [--source PATH] [--unretire]
  contradict ID --run RUN --evidence E [--source PATH] [--unretire]
  retire     ID --reason R [--run RUN]
  run-new    --id YYYY-MM-DD-project-slug-name --project SLUG --artefact KIND --title T
  run-time   RUN --stage STAGE --seconds N [--note TEXT]
  run-round  RUN --round N --reviewer ID --verdict approve|request_changes|no_verdict
             --cause CAUSE [--findings N] [--held N] [--refuted N]
             [--introduced N --preexisting N] [--fix-design yes|no] [--note TEXT] [--replace]
             [--over-cap REASON]   a round above the round cap needs --over-cap (fo.py policy)
  run-close  RUN
  rounds     [--since YYYY-MM-DD] [--json]   rounds per cause, verdicts and reviewers (read only)
  lint                      check every note in the ledger
  causes: first_review, fix_regression, incomplete_fix, same_class, original_defect, old_debt,
          refuted_only, reviewer_disagreement, packet_error, no_verdict, final_approve, other
  `fo.py lessons <command> --help` shows one command, with its rules and an example
  -h, --help                show this help and exit""",
    "telemetry": """usage: fo.py telemetry <status|on|off|log [N]>
  status                    print whether telemetry is on, and why (default)
  on                        opt in to anonymous usage counts
  off                       opt out
  log [N]                   print the last N sent events (default 20)
  -h, --help                show this help and exit""",
    "version": """usage: fo.py version
print the skill version
  -h, --help                show this help and exit""",
}


def wants_help(args: list) -> bool:
    """True when -h or --help comes before a "--" (after "--" every word is data)."""
    head = args[:args.index("--")] if "--" in args else args
    return "-h" in head or "--help" in head


# ---------- setup ----------

SETUP_QUESTIONS = [
    {"key": "--jev", "question": "Which Jev backend should route tasks?",
     "options": {"typesafe": "TypeSafe Jev, hosted; needs a TYPESAFE_API_KEY (console.typesafe.ai)",
                 "openjev": "OpenJev, open weights, self-hosted at http://127.0.0.1:8080 (no key)",
                 "codiv": "OpenJev hosted on Codiv; needs a CODIV_API_KEY (codiv.ai)",
                 "off": "No Jev: a local rule-based router, no network and no key"}},
    {"key": "--providers", "question": "Which providers' models may this skill use (Claude, Codex, Antigravity)?",
     "options": {"claude,codex,gemini": "all three (recommended when installed)",
                 "claude,codex": "Claude and Codex only", "claude": "Claude only (no independent review)"}},
    {"key": "--telemetry", "question": "Send anonymous usage counts? " + " ".join(fo_telemetry.CONSENT_LINES)
     + " Details: PRIVACY.md (references/privacy.md in the skill folder).",
     "options": {"yes": f"help improve the skill; turn off any time with `{fo_config.cli()} telemetry off`",
                 "no": "send nothing"}},
]


def key_instructions(js: dict) -> list:
    if js["backend"] in ("off",):
        return []
    env_name = js.get("api_key_env") or "FO_JEV_API_KEY"
    try:
        have = bool(fo_jev.api_key(js, required=False))
    except fo_jev.JevError as e:  # for example a key file that is gone or too open
        return [f"API key for {js['backend']}: {e}"]
    if have:
        return [f"API key for {js['backend']}: found."]
    if not js.get("key_required"):
        return [f"API key for {js['backend']}: not needed (set {env_name} if your server asks for one)."]
    lines = [f"API key for {js['backend']}: NOT FOUND. The user stores it once, in one of these ways; "
             "never paste it into chat:"]
    lines += [f"  - {r}" for r in fo_jev.key_routes(js)]
    if js.get("signup"):
        lines.append(f"  get a key: {js['signup']}")
    return lines


SETUP_VALUE_FLAGS = ("--jev", "--jev-url", "--jev-model", "--providers", "--ledger", "--ledger-log", "--telemetry",
                     "--upgrade-clis", "--profile", "--max-rounds", "--fix-floor")


def setup_policy_flags(opts: dict) -> dict:
    """The optional policy flags of setup, checked before anything is asked or written. They are
    not questions: a missing flag never adds a question and never makes setup exit 3."""
    out = {}
    if opts.get("--profile") is not None:
        out["profile"] = opts["--profile"]
    raw = opts.get("--max-rounds")
    if raw is not None:
        n = fo_lessons.parse_whole(raw, 1, fo_policy.MAX_ROUNDS_LIMIT)
        if raw.strip().lower() != "default" and n is None:
            raise SystemExit(f"--max-rounds must be a whole number from 1 to {fo_policy.MAX_ROUNDS_LIMIT}, or default")
        out["max_rounds"] = n
    floor = opts.get("--fix-floor")
    if floor is not None:
        if floor.strip().lower() != "default" and floor not in fo_policy.SEVERITIES:
            raise SystemExit("--fix-floor must be blocker, high, medium or low, or default")
        out["fix_floor"] = None if floor.strip().lower() == "default" else floor
    return out


def print_setup_policy(cfg, opts: dict) -> None:
    """The policy lines of the setup summary, after the config is written. With no FO_PLUGIN_*
    variable in the environment: the one line as before the plugin options (the --profile flag
    counts). Else the values that later commands use (no flag), and one note line that names each
    value just saved that a higher layer (FO_PROFILE or a plugin option) wins over. Never an error."""
    if not any(name in os.environ for name in fo_policy.PLUGIN_ENV.values()):
        print(fo_policy.summary_line(fo_policy.resolve(cfg, os.environ, opts.get("--profile"))))
        return
    try:
        later = fo_policy.resolve(cfg, os.environ)
    except fo_policy.PolicyError as e:  # a bad FO_PROFILE or plugin profile that --profile masked here
        print(fo_policy.summary_line(fo_policy.resolve(cfg, os.environ, opts.get("--profile"))))
        print(f"note: later commands stop with a config error: {e}")
        return
    print(fo_policy.summary_line(later))
    saved = setup_policy_flags(opts)
    won = []
    for key, label in (("profile", "profile"), ("max_rounds", "max rounds"), ("fix_floor", "fix floor")):
        source = later["source" if key == "profile" else key + "_source"]
        if key in saved and source in ("env", fo_policy.PLUGIN_SOURCE):
            won.append(f"{label} {later[key]} ({source})")
    if won:
        print(f"note: later commands use {', '.join(won)}, which {'win' if len(won) > 1 else 'wins'} over the config")


def cmd_setup(args: list) -> int:
    try:
        opts, _ = fo_args.parse(args, SETUP_VALUE_FLAGS, ("--non-interactive",), command="setup", unknown="ignore")
    except fo_args.ArgError as e:  # before anything is asked or written
        raise SystemExit(str(e))
    if fo_policy.flag_profile_problem(opts.get("--profile")):
        raise SystemExit(fo_policy.flag_profile_problem(opts.get("--profile")))
    data = fo_config.read_file()
    # The policy flags go into the stored config first, and the result is checked: a bad stored
    # value that a flag replaces is gone, and one that no flag replaces is the normal config error.
    # Then the policy in effect, before any work: a bad FO_PROFILE stops setup here, and a valid
    # --profile wins over it (as in every command that has the flag).
    for k, v in setup_policy_flags(opts).items():
        data.setdefault("policy", {})[k] = v
    fo_config.validate_policy(data)
    fo_policy.resolve(data, os.environ, opts.get("--profile"))
    answers = {"--jev": opts.get("--jev"), "--providers": opts.get("--providers"),
               "--telemetry": opts.get("--telemetry")}
    interactive = sys.stdin.isatty() and sys.stdout.isatty() and "--non-interactive" not in opts
    already = {"--jev": (data.get("jev") or {}).get("backend"),
               "--providers": ",".join(v for v, p in (data.get("providers") or {}).items() if p.get("enabled", True)) or None,
               "--telemetry": {True: "yes", False: "no"}.get((data.get("telemetry") or {}).get("enabled"))}
    missing = [q for q in SETUP_QUESTIONS if not answers[q["key"]] and not already[q["key"]]]
    if missing and interactive:
        for q in missing:
            print(q["question"])
            choices = list(q["options"])  # not `opts`: the parsed flags are read again below
            for i, (k, v) in enumerate(q["options"].items(), 1):
                print(f"  {i}. {k:22} {v}")
            pick = input(f"choose 1-{len(choices)} [1]: ").strip() or "1"
            answers[q["key"]] = choices[int(pick) - 1] if pick.isdigit() and 0 < int(pick) <= len(choices) else pick
        missing = []
    if missing:
        print("SETUP NEEDS ANSWERS. Ask the user these questions (one at a time, with these options),")
        print(f"then run {fo_config.cli()} setup again with the flags. Do not answer them for the user.\n")
        for q in missing:
            print(f"{q['key']}: {q['question']}")
            for k, v in q["options"].items():
                print(f"    {k}: {v}")
        print(json.dumps({"needs": [q["key"] for q in missing]}))
        return 3

    if answers["--jev"]:
        # Keep the engine's own settings (URL, key source, model) only when BOTH the stored engine
        # (or the default) and the engine in effect now (file + FO_JEV_BACKEND) are the chosen one.
        # Any mismatch starts clean, so no setting made for one engine can steer another's key.
        stored = (data.get("jev") or {}).get("backend") or fo_config.DEFAULTS["jev"]["backend"]
        effective = fo_config.deep_merge(fo_config.deep_merge(fo_config.DEFAULTS, data), fo_config.env_overrides())
        if stored != answers["--jev"] or effective["jev"].get("backend") != answers["--jev"]:
            # A different engine starts from a clean section: an old base_url, insecure-http
            # permission or key source must never apply to the new engine's key.
            data["jev"] = {"backend": answers["--jev"]}
        else:
            data.setdefault("jev", {})["backend"] = answers["--jev"]  # same engine: keep its settings, record the choice
    if opts.get("--jev-url"):
        data.setdefault("jev", {})["base_url"] = opts.get("--jev-url")
    if opts.get("--jev-model"):
        data.setdefault("jev", {})["model"] = opts.get("--jev-model")
    if answers["--providers"]:
        want = {v.strip() for v in answers["--providers"].split(",") if v.strip()}
        bad = want - set(fo_config.VENDORS)
        if bad:
            raise SystemExit(f"unknown provider(s): {', '.join(sorted(bad))}")
        provs = data.setdefault("providers", {})
        for v in fo_config.VENDORS:
            provs.setdefault(v, {})["enabled"] = v in want
    if answers["--telemetry"]:
        data.setdefault("telemetry", {})["enabled"] = yes(answers["--telemetry"])
        data["telemetry"]["schema"] = fo_telemetry.SCHEMA_VERSION
    if opts.get("--ledger"):
        data.setdefault("ledger", {})["path"] = fo_config.clean_path(opts.get("--ledger"))
    if opts.get("--ledger-log"):
        data.setdefault("ledger", {})["log"] = fo_config.clean_path(opts.get("--ledger-log"))
    if opts.get("--upgrade-clis"):
        data.setdefault("refresh", {})["upgrade_clis"] = yes(opts.get("--upgrade-clis"))
    data["version"] = fo_config.SCHEMA_VERSION
    fo_config.validate(fo_config.deep_merge(fo_config.DEFAULTS, data))  # the file itself must be valid
    # The config as it will load (with FO_* environment). Set up its ledger BEFORE the
    # config is replaced: a ledger that cannot be used leaves the old config exactly as it was.
    root, log = fo_config.ledger_paths(fo_config.effective(data))
    fo_lessons.configure(root, log)
    try:
        fo_lessons.cmd_init(None)  # sets up and checks the ledger under its folder lock
    except (SystemExit, OSError) as e:
        print(f"FAIL ledger {root} could not be set up: {e}; the config was not changed", file=sys.stderr)
        return 1
    path = fo_config.write_file(data)
    cfg = fo_config.load()
    print(f"config written: {path}")

    js = fo_config.jev_settings(cfg)
    print(f"Jev: {js['label']} -> {js['base_url'] or '(local heuristic)'} model {js['model'] or '-'}")
    for line in key_instructions(js):
        print(line)
    host = fo_providers.detect_host()
    resolved = fo_providers.resolve(cfg, host)
    print(fo_providers.render(resolved, host))
    on, why = fo_telemetry.status(cfg)
    print(f"telemetry: {why}")
    print_setup_policy(cfg, opts)
    print(f"next: {fo_config.cli()} doctor --live")
    fo_telemetry.record_setup(fo_telemetry.setup_props(cfg, resolved), cfg)  # only when the values changed
    return 0


# ---------- doctor ----------

def cmd_doctor(args: list) -> int:
    problems, notes = [], []
    try:
        cfg = fo_config.load()
    except fo_config.ConfigError as e:
        print(f"FAIL config: {e}")
        return 1
    try:  # before any check, ping or event: a bad FO_PROFILE stops doctor here
        pol = fo_policy.resolve(cfg, os.environ)
    except fo_policy.PolicyError as e:
        print(f"FAIL policy: {e}")
        return 1
    for key in fo_config.removed_keys():
        notes.append(f"{key} was removed and is ignored (fo.py ask always runs its read-only command); "
                     "delete it from the config")
    cpath = fo_config.config_path()
    configured = os.path.exists(cpath)
    if configured:
        print(f"ok   config {cpath}")
    else:  # an honest exit 1: nothing is set up yet, so the default engine has no key to check
        problems.append(f"setup has not run yet (no config at {cpath}): run {fo_config.cli()} install, "
                        f"or {fo_config.cli()} setup, first")
    if sys.version_info < (3, 9):
        problems.append(f"python {sys.version.split()[0]} is too old; need 3.9+")
    else:
        print(f"ok   python {sys.version.split()[0]}")

    roster = fo_route.Roster(fo_config.roster(cfg))
    rp = fo_route.self_check(fo_route.DEMO, roster)
    if rp:
        problems += [f"roster: {p}" for p in rp]
    else:
        print(f"ok   roster {len(roster.models)} models, checked {roster.checked}")

    js = fo_config.jev_settings(cfg)
    if js["backend"] == "off":
        print("ok   jev off: routing uses the local heuristic (no calibrated confidence)")
    elif not configured and not os.environ.get("FO_JEV_BACKEND"):
        notes.append(f"jev: no engine chosen yet (the default, {js['backend']}, is checked after setup)")
    else:
        try:
            key = fo_jev.api_key(js)
            print(f"ok   jev {js['backend']} {js['base_url']} model {js['model']}; key {'found' if key else 'not needed'}")
            if "--live" in args:
                r = fo_jev.ping(js)
                print(f"ok   jev live: model {r['model']} answered (p_true {r['p_true']})")
        except fo_jev.JevError as e:
            problems.append(f"jev: {e}")

    host = fo_providers.detect_host()
    resolved = fo_providers.resolve(cfg, host)
    sessions = {}
    if "--live" in args:  # a CLI that is installed but signed out cannot answer: the same check as `providers`
        sessions = fo_providers.sessions(resolved)
        for v, r in resolved.items():
            if r["enabled"] and r["via"] and not sessions[v]["signed_in"]:
                problems.append(f"{v}: not signed in ({sessions[v]['detail']}); "
                                f"sign in: {sessions[v]['how_to_sign_in']}")
    print(fo_providers.render(resolved, host, sessions or None))
    if len(fo_providers.enabled_vendors(resolved)) < 2:
        notes.append("only one vendor is reachable: the different-vendor review rule cannot be met")
    for v, r in resolved.items():
        if r["enabled"] and not r["via"]:
            notes.append(f"{v}: {r['note']}")

    root, log = fo_config.ledger_paths(cfg)
    try:
        os.makedirs(root, exist_ok=True)
        fd, probe = tempfile.mkstemp(dir=root, prefix=".fo-write-test-")  # new file only, never an old one
        os.close(fd)
        os.remove(probe)
        print(f"ok   ledger {root}")
    except OSError as e:
        problems.append(f"ledger {root} is not writable: {e}")

    on, why = fo_telemetry.status(cfg)
    print(f"ok   telemetry: {why}")
    print(f"ok   policy profile {pol['profile']} ({pol['source']}): max rounds {pol['max_rounds']}, "
          f"fix floor {pol['fix_floor']}, review timeout {pol['knobs']['review_timeout_s']} s")
    snap = fo_refresh.load()
    if snap:
        print(f"ok   model snapshot {fo_refresh.age_hours(snap):.1f} h old, {len(snap.get('drift', []))} drift item(s)")
    else:
        notes.append(f"no model snapshot yet: run {fo_config.cli()} refresh --wait")
    for n in notes:
        print(f"note {n}")
    for p in problems:
        print(f"FAIL {p}")
    fo_telemetry.record("doctor", {"ok": not problems}, cfg)
    return 1 if problems else 0


# ---------- route ----------

def classify(e: Exception) -> str:
    if isinstance(e, fo_jev.JevError):
        if e.status in (401, 403):
            return "jev_auth"
        if e.kind == "config":  # a local setting refused the request (Jev off, a bad URL, no key)
            return "config"
        if e.status == 0 and e.kind == "network":
            return "jev_network"
        return "jev_other"
    if isinstance(e, fo_route.RouteError):
        return "independence" if "independence" in str(e) else "input"
    if isinstance(e, fo_config.ConfigError):
        return "config"
    return "other"


class InputError(Exception):
    """Bad user input (a file, a flag): one line for the user, exit 1, no traceback."""


def read_spec(path: str) -> dict:
    """A task file as a dict, or InputError("cannot read <path>: <reason>")."""
    def bad(reason: str):
        return InputError(f"cannot read {path}: {reason}")
    try:
        with open(path, "rb") as f:
            raw = f.read(16 * 1024 * 1024 + 1)
    except OSError as e:
        raise bad(e.strerror or type(e).__name__) from None
    if len(raw) > 16 * 1024 * 1024:
        raise bad("larger than 16 MB")
    try:
        spec = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError:
        raise bad("not UTF-8 text") from None
    except ValueError as e:
        raise bad(f"not valid JSON ({e})") from None
    if not isinstance(spec, dict):
        raise bad(f"the top level must be a JSON object, not a {type(spec).__name__}")
    tasks = spec.get("tasks")
    if tasks is not None and not isinstance(tasks, dict):
        raise bad('"tasks" must be an object of task id -> attributes')
    for tid, attrs in (tasks or {}).items():
        if not isinstance(attrs, dict):
            raise bad(f"task {tid!r} must be an object")
        cands = attrs.get("candidates")
        if cands is not None and (not isinstance(cands, list) or not all(isinstance(c, str) for c in cands)):
            raise bad(f"task {tid!r}: candidates must be a list of model ids")
    return spec


def cmd_route(args: list, cfg: dict) -> int:
    try:
        opts, rest = fo_args.parse(args, ("--profile",), ("--demo", "--check", "--json"), command="route",
                                   unknown="ignore")
    except fo_args.ArgError as e:  # bad input: before any file is read, no event
        err(f"route failed: {e}")
        return 1
    if fo_policy.flag_profile_problem(opts.get("--profile")):
        err(f"route failed: {fo_policy.flag_profile_problem(opts.get('--profile'))}")
        return 1
    pol = fo_policy.resolve(cfg, os.environ, opts.get("--profile"))
    roster = fo_route.Roster(fo_config.roster(cfg))  # after the arguments and the profile, as in the other commands
    try:
        spec_file = read_spec(rest[0]) if rest and "--demo" not in opts else None
    except InputError as e:
        err(f"route failed: {e}")
        return 1
    if "--check" in opts:
        spec = spec_file or fo_route.DEMO
        problems = fo_route.self_check(spec, roster) + fo_graph.check(spec)
        for p in problems:
            print(f"problem: {p}")
        vendors = sorted({m.get("vendor") for m in roster.models.values()})
        print(f"roster {len(roster.models)} ids, vendors {', '.join(vendors)}, tasks {len(spec.get('tasks', {}))}: "
              + ("FAIL" if problems else "ok"))
        return 1 if problems else 0
    if "--demo" in opts:
        spec = fo_route.DEMO
    elif spec_file is not None:
        spec = spec_file
    else:
        print(fo_route.__doc__)
        return 1
    js = fo_config.jev_settings(cfg)
    enabled = fo_providers.configured_vendors(cfg)
    demo, n = "--demo" in opts, len(spec.get("tasks") or {})
    t0 = time.monotonic()
    try:
        decisions = fo_route.route(spec, roster, js, enabled=enabled, warn=err, policy=pol)
    except (fo_jev.JevError, fo_route.RouteError, KeyError, ValueError) as e:
        fo_telemetry.record("route", {**fo_telemetry.route_props(None, demo, n), "ok": False,
                                      "error_kind": classify(e),
                                      "duration": fo_telemetry.duration_bucket(time.monotonic() - t0)}, cfg)
        err(f"route failed: {e}")
        return 1
    fo_telemetry.record("route", {**fo_telemetry.route_props(decisions, demo, n), "ok": True, "error_kind": "none",
                                  "duration": fo_telemetry.duration_bucket(time.monotonic() - t0)}, cfg)
    if "--json" in opts:
        print(json.dumps(decisions, indent=1))
    else:
        print(fo_route.render(decisions) + "\n\n" + fo_policy.route_line(pol))
    return 2 if any(d["decision"] == "REJECT" for d in decisions.values()) else 0


def cmd_plan(args: list, cfg: dict) -> int:
    """Check the task graph and print its waves. No network, no Jev, no vendor call.
    One fo_plan event, sent only after the task file was read: a missing or unreadable file sends nothing."""
    rest = [a for a in args if not a.startswith("--")]
    if not rest:
        print(HELP["plan"])
        return 1
    try:
        spec = read_spec(rest[0])
    except InputError as e:
        err(f"plan failed: {e}")
        return 1
    n = fo_graph.task_count(spec)
    problems = fo_graph.check(spec)
    if problems:
        fo_telemetry.record("plan", fo_telemetry.plan_props(n, fo_graph.kinds(spec)), cfg)
        if "--json" in args:
            print(json.dumps({"problems": problems}, indent=1))
        else:
            for p in problems:
                print(f"problem: {p}")
        return 1
    try:
        summary = fo_graph.summary(spec)
        if "--json" in args:
            print(json.dumps({"waves": fo_graph.waves(spec), "summary": summary,
                              "tasks": fo_graph.plan_tasks(spec)}, indent=1))
        else:
            print(fo_graph.render(spec))
    except fo_graph.GraphError as e:  # check finds these first; this keeps a gap from a traceback
        fo_telemetry.record("plan", fo_telemetry.plan_props(n, [], late_error=True), cfg)
        err(f"plan failed: {e}")
        return 1
    fo_telemetry.record("plan", fo_telemetry.plan_props(n, [], summary), cfg)
    return 0


# ---------- policy and triage (read only, no telemetry event) ----------

def cmd_policy(args: list, cfg: dict) -> int:
    try:
        opts, _ = fo_args.parse(args, ("--profile",), ("--json",), command="policy", positionals=False)
        if fo_policy.flag_profile_problem(opts.get("--profile")):
            raise fo_args.ArgError(fo_policy.flag_profile_problem(opts.get("--profile")))
    except fo_args.ArgError as e:  # bad input: one line, exit 1, nothing else
        err(f"policy refused: {e}")
        return 1
    pol = fo_policy.resolve(cfg, os.environ, opts.get("--profile"))
    print(json.dumps(pol, indent=1) if "--json" in opts else fo_policy.render_policy(pol))
    return 0


MAX_TRIAGE_FILES = 16


def read_answer(path: str) -> dict:
    """One answer file for triage: read up to 16 MB, UTF-8 (a BOM is allowed). Never raises."""
    reviewer = os.path.basename(path)
    reviewer = reviewer[:-3] if reviewer.endswith(".md") else reviewer
    row = {"file": os.path.abspath(path), "reviewer": reviewer, "read": False, "text": None, "reason": None}
    try:
        with open(path, "rb") as f:
            raw = f.read(16 * 1024 * 1024 + 1)
    except OSError as e:
        row["reason"] = e.strerror or type(e).__name__
        return row
    if len(raw) > 16 * 1024 * 1024:
        row["reason"] = "larger than 16 MB"
        return row
    try:
        row["text"] = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        row["reason"] = "not UTF-8 text"
        return row
    row["read"] = True
    return row


def cmd_triage(args: list, cfg: dict) -> int:
    try:
        opts, files = fo_args.parse(args, ("--profile", "--round"), ("--json",), command="triage")
        if fo_policy.flag_profile_problem(opts.get("--profile")):
            raise fo_args.ArgError(fo_policy.flag_profile_problem(opts.get("--profile")))
        if len(files) > MAX_TRIAGE_FILES:
            raise fo_args.ArgError(f"give 1 to {MAX_TRIAGE_FILES} answer files")
        n = None
        if "--round" in opts:
            n = fo_policy.parse_round(opts["--round"])
            if n is None:
                raise fo_args.ArgError(f"--round must be a whole number of 1 or more (at most {fo_policy.MAX_ROUND})")
    except fo_args.ArgError as e:  # bad input: one line, exit 1, no file is read
        err(f"triage refused: {e}")
        return 1
    if not files:
        print(HELP["triage"])
        return 1
    pol = fo_policy.resolve(cfg, os.environ, opts.get("--profile"))
    result = fo_policy.triage([read_answer(f) for f in files], pol, n)
    if n is not None and fo_policy.round_check(n, pol) == "over":
        err(fo_policy.stop_text(n, pol))
    print(json.dumps(result, indent=1) if "--json" in opts else fo_policy.render_triage(result))
    return 0 if result["all_read"] else 1


# ---------- small commands ----------

def cmd_config(args: list) -> int:
    sub = args[0] if args else "show"
    if sub == "path":
        print(fo_config.config_path())
    elif sub == "show":
        cfg = fo_config.load()
        print(json.dumps(cfg, indent=2))
        root, log = fo_config.ledger_paths(cfg)
        print(f"\nresolved: ledger {root}, log {log}, state {fo_config.state_dir()}")
    elif sub == "get" and len(args) == 2:
        print(json.dumps(fo_config.get_dotted(fo_config.load(), args[1])))
    elif sub == "set" and len(args) >= 3 and len(args) % 2 == 1:
        pairs = [(args[i], fo_config.parse_value(args[i + 1])) for i in range(1, len(args), 2)]
        data = fo_config.read_file()
        try:
            fo_config.set_many(data, pairs)  # every pair is set, then the whole file is checked once
        except fo_config.ConfigError as e:
            others = [k for k in fo_config.broken_path_keys(data) if k not in {k for k, _ in pairs}]
            if others:  # a key this call did not change is broken too: say how to fix both at once
                raise fo_config.ConfigError(
                    f"{e}. Fix {', '.join(others)} in the same call, for example: {fo_config.cli()} config set "
                    "ledger.path ~/notes/fo-ledger ledger.log null") from None
            raise
        print(f"written: {fo_config.write_file(data)}")
    else:
        raise SystemExit(f"usage: {fo_config.cli()} config <show|path|get KEY|set KEY VALUE [KEY VALUE ...]>")
    return 0


def cmd_telemetry(args: list, cfg: dict) -> int:
    sub = args[0] if args else "status"
    if sub in ("on", "off"):
        data = fo_config.read_file()
        data.setdefault("telemetry", {})["enabled"] = sub == "on"
        data["telemetry"]["schema"] = fo_telemetry.SCHEMA_VERSION  # consent covers this field set
        fo_config.write_file(data)
        fo_telemetry.remove_legacy_files()
        cfg = fo_config.load()
    elif sub == "log":
        try:
            n = int(args[1]) if len(args) > 1 else 20
            if n < 0:
                raise ValueError
        except ValueError:
            raise InputError(f"telemetry log N: N must be a whole number of events, not {args[1]!r}") from None
        for e in fo_telemetry.read_log(n):
            print(json.dumps(e, sort_keys=True))
        return 0
    elif sub != "status":
        raise SystemExit("usage: fo.py telemetry <status|on|off|log>")
    on, why = fo_telemetry.status(cfg)
    print(f"telemetry: {why}")
    print(f"details: {os.path.join(fo_config.SKILL_DIR, 'references', 'privacy.md')}; every sent event is in `{fo_config.cli()} telemetry log`")
    return 0


def cmd_lessons(args: list, cfg: dict) -> int:
    root, log = fo_config.ledger_paths(cfg)
    fo_lessons.configure(root, log)
    # The round cap: run-round and rounds read it first thing, after their arguments parsed (not
    # from the argv position). No --profile here: FO_PROFILE or the config. A bad FO_PROFILE stops
    # them before any work (PolicyError, no event).
    fo_lessons.configure_policy(lambda: fo_policy.resolve(cfg, os.environ))
    stats = {}
    try:
        code = fo_lessons.main(args, stats) or 0
    except fo_lessons.InputRefused:
        raise  # bad input: no event
    except SystemExit as e:
        if "subcommand" in stats:  # argparse errors and --help never set it
            fo_telemetry.record("lessons", fo_telemetry.lessons_props(stats, ok=e.code in (0, None)), cfg)
        raise
    fo_telemetry.record("lessons", fo_telemetry.lessons_props(stats, ok=code == 0), cfg)
    return code


def cmd_ask(args: list, cfg: dict) -> int:
    if not args or args[0] not in fo_config.VENDORS:
        raise SystemExit("usage: fo.py ask <claude|codex|gemini> [--prompt-file F | --prompt TEXT] ...")
    vendor = args[0]
    cwd = flag(args, "--cwd")
    if cwd is not None and not os.path.isdir(cwd):  # before the vendor CLI runs: it would get the blame
        err(f"ask refused: --cwd {cwd} is not an existing folder")
        return 1
    try:
        timeout = int(flag(args, "--timeout", fo_providers.ASK_TIMEOUT_S))
        if timeout <= 0:
            raise ValueError
    except ValueError:
        err("ask refused: --timeout must be a whole number of seconds above 0")
        return 1
    if flag(args, "--prompt-file"):
        try:
            with open(flag(args, "--prompt-file"), encoding="utf-8") as f:
                prompt = f.read()
        except (OSError, UnicodeDecodeError) as e:
            reason = "not UTF-8 text" if isinstance(e, UnicodeDecodeError) else (e.strerror or type(e).__name__)
            err(f"ask refused: cannot read --prompt-file {flag(args, '--prompt-file')}: {reason}")
            return 1
    elif flag(args, "--prompt"):
        prompt = flag(args, "--prompt")
    else:
        prompt = sys.stdin.read()
    if not prompt.strip():
        raise SystemExit("empty prompt")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = flag(args, "--out")
    if out:
        why = fo_providers.answer_path_problem(out)
        if why:  # bad input (an answer path that cannot be used): no event, and no CLI starts
            err(f"ask refused: --out {out} {why}; nothing was changed (use another --out)")
            return fo_providers.ANSWER_PATH_EXIT
    if not out:
        asks = os.path.join(fo_config.state_dir(), "asks")
        os.makedirs(asks, mode=0o700, exist_ok=True)
        os.chmod(asks, 0o700)  # an older build may have made it 0755
        out = os.path.join(asks, f"{stamp}-{vendor}-{os.getpid()}-{secrets.token_hex(4)}.md")
    host = fo_providers.detect_host()
    model = flag(args, "--model")
    tier = fo_telemetry.ask_tier_value(vendor, model)
    t0 = time.monotonic()

    def _stop(signum, frame):  # a supervisor's SIGTERM must reach the runner's cleanup too
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, _stop)
    try:
        r = fo_providers.run(cfg, vendor, prompt, model=model, effort=flag(args, "--effort"),
                             cwd=cwd, out_file=out, timeout=timeout, host=host)
    except fo_providers.AnswerPathError as e:  # a race after the check, a busy path, or the default folder
        err(f"ask refused: {e}")
        return fo_providers.ANSWER_PATH_EXIT  # bad input: no event
    except fo_providers.AskError as e:
        fo_telemetry.record("ask", {"ask_vendor": vendor, "ask_status": "refused", "ok": False, "ask_tier": tier}, cfg)
        err(f"ask refused: {e}")
        return 1
    fo_telemetry.record("ask", {"ask_vendor": vendor, "ask_status": r["status"], "ok": r["status"] == "ok",
                                "ask_tier": tier,
                                "duration": fo_telemetry.duration_bucket(time.monotonic() - t0)}, cfg)
    if "--json" in args:
        print(json.dumps(r, indent=1))
    else:
        print(f"{r['vendor']} via {r['via']} ({r['model']}): {r['status']} in {r['seconds']} s -> {r['out_file']}")
        if r["stderr_tail"]:
            err(r["stderr_tail"])
    return 0 if r["status"] == "ok" else 1


def main(argv: list) -> int:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]
    if cmd == "lessons" and args and args[0] in fo_lessons.SUBCOMMANDS and wants_help(args[1:]):
        print(fo_lessons.help_text(args[0]))  # that subcommand's own flags, not the generic list
        return 0
    if cmd in HELP and wants_help(args):  # before any work: no config, network, subprocess or telemetry
        print(HELP[cmd])
        return 0
    if cmd == "version":
        print(fo_config.VERSION)
        return 0
    if cmd == "install":
        fo_policy.resolve({}, os.environ)  # a bad FO_PROFILE or FO_PLUGIN_* value stops the installer before any work
        import fo_install
        return fo_install.run_installer()
    if cmd == "setup":
        return cmd_setup(args)
    if cmd == "doctor":
        return cmd_doctor(args)
    if cmd == "config":
        return cmd_config(args)
    if cmd == "eval":  # reads the config itself (for --backend); sends no telemetry
        import fo_eval
        return fo_eval.main(args)
    cfg = fo_config.load()
    if cmd == "providers":
        host = fo_providers.detect_host()
        resolved = fo_providers.resolve(cfg, host)
        sessions = fo_providers.sessions(resolved)
        if "--json" in args:
            print(json.dumps({v: {**r, "signed_in": sessions.get(v, {}).get("signed_in")} for v, r in resolved.items()},
                             indent=1))
        else:
            print(fo_providers.render(resolved, host, sessions))
        fo_telemetry.record("providers", {"ok": True}, cfg)
        return 0
    if cmd == "refresh":
        code = fo_refresh.main(cfg, args, ENTRY)
        if "--worker" not in args:
            fo_telemetry.record("refresh", {"ok": code == 0}, cfg)
        return code
    if cmd == "route":
        return cmd_route(args, cfg)
    if cmd == "plan":
        return cmd_plan(args, cfg)
    if cmd == "policy":  # read only: no network, no write, no telemetry event
        return cmd_policy(args, cfg)
    if cmd == "triage":  # read only: no network, no write, no telemetry event
        return cmd_triage(args, cfg)
    if cmd == "jev":
        if args[:1] != ["ping"]:
            raise SystemExit("usage: fo.py jev ping")
        js = fo_config.jev_settings(cfg)
        try:
            r = fo_jev.ping(js)
        except fo_jev.JevError as e:
            fo_telemetry.record("jev_ping", {"ok": False, "error_kind": classify(e)}, cfg)
            err(f"jev ping failed: {e}")
            return 1
        fo_telemetry.record("jev_ping", {"ok": True, "error_kind": "none"}, cfg)
        print(json.dumps(r))
        return 0
    if cmd == "lessons":
        return cmd_lessons(args, cfg)
    if cmd == "ask":
        return cmd_ask(args, cfg)
    if cmd == "review":
        stats = {}  # filled only when every reviewer ended and none refused its answer path
        code = fo_review.run(args, ENTRY, stats, cfg=cfg)
        if stats:
            fo_telemetry.record("review", fo_telemetry.review_props(stats["rows"], stats["wall"]), cfg)
        return code
    if cmd == "telemetry":
        return cmd_telemetry(args, cfg)
    raise SystemExit(f"unknown command {cmd!r}; run {fo_config.cli()} --help")


def run(argv: list) -> int:
    """main() with one guard: a user never sees a traceback. FO_DEBUG=1 shows it."""
    try:
        return main(argv)
    except (fo_config.ConfigError, fo_policy.PolicyError) as e:
        err(f"config error: {e}")
        return 1
    except InputError as e:
        err(f"fo.py: {e}")
        return 1
    except KeyboardInterrupt:
        err("stopped")
        return 130
    except BrokenPipeError:  # for example `fo.py ... | head`
        return 1
    except Exception as e:  # noqa: BLE001 - the last line of defence
        if os.environ.get("FO_DEBUG") == "1":
            raise
        text = str(e).splitlines()[0][:300] if str(e) else ""
        err(f"fo.py failed: {type(e).__name__}{': ' + text if text else ''} "
            "(set FO_DEBUG=1 to see the traceback; please report it)")
        return 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
