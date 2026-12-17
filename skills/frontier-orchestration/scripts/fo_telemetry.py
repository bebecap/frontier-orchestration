"""Anonymous, opt-in usage telemetry. See PRIVACY.md at the repository root.

See references/privacy.md (the same text as PRIVACY.md at the repository root).

Off unless ALL of these hold:
    - the user opted in (`fo.py telemetry on`, or the consent question in `fo.py setup`)
    - DO_NOT_TRACK is not set to 1, FO_TELEMETRY_DISABLED is not set, FO_TELEMETRY is not 0
    - not running in CI
    - this build has a collector configured (data/telemetry.json)

What is sent: at most one event per command run, with only the keys in EVENT_PROPS below. Every
value is a closed list: an enum value, a bucket label or a boolean. There is no free text and no
path. A count of 0, 1 or 2 may be sent as it is; a larger count only as a range. Never prompts,
task text, file paths, repository names, model output, error text, hostnames, user names or keys.
A command that stops on bad input sends nothing.
There is no install id: each event carries a new random UUID (the PostHog format needs one) that
is never stored or reused, so two events cannot be linked.
Every event is written to a local audit log first: `fo.py telemetry log` shows it.
FO_TELEMETRY_DEBUG=1 prints the event to stderr and sends nothing.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
import uuid

import fo_config

SCHEMA_VERSION = 5  # consent is recorded per schema version; ANY field change (added or removed) bumps it
LEGACY_FILES = ("telemetry-id.json", "telemetry-period-pending.json", "telemetry-ack-day", "telemetry-ack-month")
LOG_KEEP = 500
AUDIT_LOCK_WAIT_S = 0.5
# The last setup values (not host or fo_version) that the collector accepted. Only the detached
# sender writes this file, and only after a 2xx answer. It is never sent.
SETUP_STATE = "telemetry-setup.json"

# Exactly the collector's allowlist (collector/schema-v5.json): same keys, same order.
EVENTS = ("setup", "doctor", "providers", "refresh", "route", "plan", "review", "jev_ping", "lessons", "ask")
ENUMS = {
    "host": ("claude-code", "codex", "agy", "unknown", "other"),
    "platform": ("darwin-arm64", "darwin-x86_64", "linux-arm64", "linux-x86_64", "other"),
    "python": ("lt3.11", "3.11-3.12", "3.13plus"),
    "jev_backend": ("typesafe", "openjev", "codiv", "custom", "off"),
    "vendors": ("none", "claude", "codex", "gemini", "claude+codex", "claude+gemini", "codex+gemini",
                "claude+codex+gemini"),
    "duration": ("lt1s", "1to10s", "10to60s", "1to5m", "5to15m", "gt15m"),
    "error_kind": ("none", "config", "input", "independence", "jev_auth", "jev_network", "jev_other", "ledger", "other"),
    "n_tasks": ("demo", "0", "1", "2-4", "5-9", "10plus"),
    "n_escalate": ("0", "1plus"),
    "n_reject": ("0", "1plus"),
    "n_review_tests": ("0", "1plus"),
    "n_review_one": ("0", "1plus"),
    "n_review_two": ("0", "1plus"),
    "n_waves": ("0", "1", "2-4", "5-9", "10plus"),
    "n_widest": ("0", "1", "2-4", "5-9", "10plus"),
    "plan_refusal": ("none", "field", "cycle", "write_overlap", "verify_missing", "review_no_deps",
                     "integrate_missing", "several", "other"),
    "n_reviewers": ("1", "2", "3-4"),
    "n_no_verdict": ("0", "1", "2plus"),
    "review_claude": ("unused", "ok", "timeout", "failed"),
    "review_codex": ("unused", "ok", "timeout", "failed"),
    "review_gemini": ("unused", "ok", "timeout", "failed"),
    "subcommand": ("recall", "add", "reinforce", "contradict", "retire", "run-new", "run-time", "run-close", "lint",
                   "init"),
    "stage": ("write", "check", "review", "verify", "fix", "integrate", "wait", "other"),
    "slowest_stage": ("write", "check", "review", "verify", "fix", "integrate", "wait", "other", "none"),
    "recorded_time": ("none", "lt10m", "10to60m", "1to4h", "gt4h"),
    "n_recalled": ("0", "1", "2-5", "6plus"),
    "ask_vendor": ("claude", "codex", "gemini"),
    "ask_status": ("ok", "failed", "timeout", "empty", "refused"),
    "ask_tier": ("default", "top", "frontier", "mid", "small", "other"),
}
INTS = ()
BOOLS = ("ok",)
VENDOR_KEYS = ()
VIA = ()
STRINGS = {}
# A release key keeps a value from RELEASES; any other string becomes "other".
RELEASE_KEYS = ("fo_version",)
RELEASES = ("0.1.0", "0.1.1", "0.2.0", "0.2.1", "0.2.2")  # a new release adds its version here and to collector/versions.json
UNSCOPED = ("fo_version", "host")  # the collector stores these as any.<key>, never per event
EVENT_PROPS = {
    "setup": ("fo_version", "host", "ok", "platform", "python", "jev_backend", "vendors"),
    "doctor": ("fo_version", "host", "ok"),
    "providers": ("fo_version", "host", "ok"),
    "refresh": ("fo_version", "host", "ok"),
    "route": ("fo_version", "host", "ok", "error_kind", "duration", "n_tasks", "n_escalate", "n_reject",
              "n_review_tests", "n_review_one", "n_review_two"),
    "plan": ("fo_version", "host", "ok", "plan_refusal", "n_tasks", "n_waves", "n_widest"),
    "review": ("fo_version", "host", "ok", "duration", "n_reviewers", "n_no_verdict", "review_claude",
               "review_codex", "review_gemini"),
    "jev_ping": ("fo_version", "host", "ok", "error_kind"),
    "lessons": ("fo_version", "host", "ok", "subcommand", "stage", "slowest_stage", "recorded_time", "n_recalled"),
    "ask": ("fo_version", "host", "ok", "ask_vendor", "ask_status", "ask_tier", "duration"),
}
PROPS = tuple(dict.fromkeys(k for keys in EVENT_PROPS.values() for k in keys))
# The consent text that setup and the installer show, one short line each (the installer box cuts
# longer lines). It names every field category of EVENT_PROPS; a test keeps it equal to PRIVACY.md.
CONSENT_LINES = (
    "Sends: command name, skill version, agent host, outcome.",
    "Times as ranges. Counts of 0, 1 or 2 may be exact, larger as ranges.",
    "Setup also: OS and CPU type, Python range, decision engine,",
    "enabled providers. Ask and review also: the providers used.",
    "Ask also: the model tier. Lessons also: subcommand and work stage.",
    "Never: prompts, code, file paths, model output, keys, any persistent id.",
)
# fo_review statuses to the review_<vendor> enum. "empty" has no verdict, so it counts as failed.
# A reviewer that the provider layer refused (no transport, vendor disabled) prints no JSON
# status, so fo_review counts it as "failed" too.
REVIEW_STATUS_MAP = {"ok": "ok", "timeout": "timeout", "failed": "failed", "empty": "failed"}
TIERS = ("top", "frontier", "mid", "small")

CI_VARS = ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE", "CIRCLECI", "TRAVIS", "TF_BUILD",
           "JENKINS_URL", "TEAMCITY_VERSION", "BITBUCKET_BUILD_NUMBER", "CODEBUILD_BUILD_ID")


def collector() -> dict:
    try:
        with open(os.path.join(fo_config.DATA_DIR, "telemetry.json"), encoding="utf-8") as f:
            c = json.load(f)
    except (OSError, ValueError):
        return {}
    env_url = os.environ.get("FO_TELEMETRY_ENDPOINT", "").strip()
    env_key = os.environ.get("FO_TELEMETRY_KEY", "").strip()
    if env_url:
        c["endpoint"] = env_url
    if env_key:
        c["project_key"] = env_key
    return c


def in_ci() -> bool:
    return any(os.environ.get(v, "").strip() not in ("", "0", "false") for v in CI_VARS)


def status(cfg: dict) -> tuple[bool, str]:
    """(on, reason)."""
    if os.environ.get("DO_NOT_TRACK", "").strip() == "1":
        return False, "DO_NOT_TRACK=1"
    if os.environ.get("FO_TELEMETRY_DISABLED", "").strip() not in ("", "0"):
        return False, "FO_TELEMETRY_DISABLED is set"
    if in_ci():
        return False, "running in CI"
    enabled = (cfg.get("telemetry") or {}).get("enabled")
    if enabled is True and (cfg.get("telemetry") or {}).get("schema") != SCHEMA_VERSION:
        return False, (f"the event fields changed (schema {SCHEMA_VERSION}); read PRIVACY.md, then "
                       f"run {fo_config.cli()} telemetry on to opt in again")
    if enabled is False:
        return False, f"off: the user opted out ({fo_config.cli()} telemetry on to opt in)"
    if enabled is not True:
        return False, f"not opted in ({fo_config.cli()} telemetry on to opt in)"
    c = collector()
    if not c.get("endpoint") or not c.get("project_key"):
        return False, "no collector configured in this build"
    return True, f"on, sending to {c['endpoint']}"


# ---------- legacy files ----------

def remove_legacy_files() -> None:
    """Earlier builds kept an install id and flag files. This build reads none of them; delete them."""
    for name in LEGACY_FILES:
        try:
            os.remove(os.path.join(fo_config.state_dir(), name))
        except OSError:
            pass


# ---------- value helpers (each returns a closed value) ----------

def python_bucket(version_info=None) -> str:
    major, minor = tuple(version_info or sys.version_info)[:2]
    if (major, minor) < (3, 11):
        return "lt3.11"
    return "3.11-3.12" if (major, minor) < (3, 13) else "3.13plus"


def platform_value(sys_platform: str | None = None, machine: str | None = None) -> str:
    s = sys.platform if sys_platform is None else sys_platform
    m = (platform.machine() if machine is None else machine).lower()
    os_name = "darwin" if s == "darwin" else "linux" if s.startswith("linux") else ""
    arch = "arm64" if m in ("arm64", "aarch64") else "x86_64" if m in ("x86_64", "amd64") else ""
    value = f"{os_name}-{arch}"
    return value if value in ENUMS["platform"] else "other"


def host_value() -> str:
    import fo_providers  # here, not at the top: fo_providers is not needed for most of this module
    h = fo_providers.detect_host()
    return h if h in ENUMS["host"] else "other"


def base_props() -> dict:
    """The fields that build() adds to every event. clean() keeps python and platform on setup only."""
    return {"fo_version": fo_config.VERSION if fo_config.VERSION in RELEASES else "other",
            "host": host_value(), "python": python_bucket(), "platform": platform_value()}


def duration_bucket(seconds: float) -> str:
    for limit, label in ((1, "lt1s"), (10, "1to10s"), (60, "10to60s"), (300, "1to5m"), (900, "5to15m")):
        if seconds < limit:
            return label
    return "gt15m"


def size_bucket(n: int) -> str:
    return "0" if n <= 0 else "1" if n == 1 else "2-4" if n <= 4 else "5-9" if n <= 9 else "10plus"


def any_bucket(n: int) -> str:
    return "1plus" if n > 0 else "0"


def c3_bucket(n: int) -> str:
    return "0" if n <= 0 else "1" if n == 1 else "2plus"


def recalled_bucket(n: int) -> str:
    return "0" if n <= 0 else "1" if n == 1 else "2-5" if n <= 5 else "6plus"


def reviewers_bucket(n: int) -> str:
    return "1" if n <= 1 else "2" if n == 2 else "3-4"


def recorded_time_bucket(total_s: float, valid_rows: int) -> str:
    if valid_rows <= 0:
        return "none"
    return "lt10m" if total_s < 600 else "10to60m" if total_s < 3600 else "1to4h" if total_s < 14400 else "gt4h"


def vendors_value(resolved: dict) -> str:
    """The enabled vendors, joined by + in the fixed vendor order, or none."""
    names = [v for v in ("claude", "codex", "gemini") if (resolved.get(v) or {}).get("enabled")]
    value = "+".join(names) or "none"
    return value if value in ENUMS["vendors"] else "none"


def ask_tier_value(vendor: str, model: str | None) -> str:
    """The roster tier of --model for this vendor only. Reads the shipped roster, never the user's.

    No model: default. A match outside the four tiers, or no match: other."""
    if not model:
        return "default"
    try:
        with open(os.path.join(fo_config.DATA_DIR, "roster.json"), encoding="utf-8") as f:
            models = json.load(f)["models"]
        want = str(model).lower()
        for mid, entry in models.items():
            if not isinstance(entry, dict) or entry.get("vendor") != vendor:
                continue
            # The roster key, its aliases and its exact id (the full name that the vendor CLI takes).
            names = [mid] + [a for a in (entry.get("aliases") or []) if isinstance(a, str)]
            if isinstance(entry.get("exact"), str):
                names.append(entry["exact"])
            if want in (n.lower() for n in names):
                return entry.get("tier") if entry.get("tier") in TIERS else "other"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return "other"


def route_props(decisions: dict | None, demo: bool, n: int) -> dict:
    """n_tasks, and on success five 0/1plus fields. decisions is None when the route failed."""
    out = {"n_tasks": "demo" if demo else size_bucket(n)}
    if decisions is not None:
        ds = [d for d in decisions.values() if isinstance(d, dict)]
        out["n_escalate"] = any_bucket(sum(d.get("decision") == "ESCALATE" for d in ds))
        out["n_reject"] = any_bucket(sum(d.get("decision") == "REJECT" for d in ds))
        for tier in ("tests", "one", "two"):
            out[f"n_review_{tier}"] = any_bucket(sum(d.get("review") == tier for d in ds))
    return out


def plan_props(n_tasks: int, kinds: list, summary: dict | None = None, late_error: bool = False) -> dict:
    """ok, plan_refusal and n_tasks; on success also n_waves and n_widest from fo_graph.summary()."""
    out = {"n_tasks": size_bucket(n_tasks)}
    if late_error:
        return {**out, "ok": False, "plan_refusal": "other"}
    if kinds:
        kind = kinds[0] if len(set(kinds)) == 1 else "several"
        return {**out, "ok": False, "plan_refusal": kind if kind in ENUMS["plan_refusal"] else "other"}
    out.update(ok=True, plan_refusal="none")
    if summary is not None:
        out.update(n_waves=size_bucket(summary.get("waves", 0)), n_widest=size_bucket(summary.get("widest_wave", 0)))
    return out


def review_props(rows: list, wall: float) -> dict:
    """One fo_review event from the reviewer rows of fo_review.run()."""
    statuses = [REVIEW_STATUS_MAP.get(r.get("status"), "failed") for r in rows]
    out = {"ok": bool(rows) and all(s == "ok" for s in statuses), "duration": duration_bucket(wall),
           "n_reviewers": reviewers_bucket(len(rows)), "n_no_verdict": c3_bucket(sum(s != "ok" for s in statuses))}
    worst = ("failed", "timeout", "ok")
    for vendor in ("claude", "codex", "gemini"):
        mine = [s for r, s in zip(rows, statuses) if r.get("vendor") == vendor]
        out[f"review_{vendor}"] = next((w for w in worst if w in mine), "unused")
    return out


def lessons_props(stats: dict, ok: bool) -> dict:
    """subcommand and ok; the detail keys only on success and only when fo_lessons filled them."""
    out = {"subcommand": stats.get("subcommand"), "ok": bool(ok)}
    if not ok:
        return out
    if "stage" in stats:
        out["stage"] = stats["stage"]
    if "n_recalled" in stats:
        out["n_recalled"] = recalled_bucket(stats["n_recalled"])
    if "timing" in stats:
        per, _bad = stats["timing"]
        total = sum(per.values())
        order = sorted(per, key=lambda s: (-per[s], ENUMS["stage"].index(s) if s in ENUMS["stage"] else 99))
        out["slowest_stage"] = order[0] if total > 0 else "none"  # the same pick that run-close prints
        out["recorded_time"] = recorded_time_bucket(total, len(per))
    return out


def setup_props(cfg: dict, resolved: dict) -> dict:
    return {"ok": True, "jev_backend": fo_config.jev_settings(cfg)["backend"], "vendors": vendors_value(resolved)}


# ---------- payload ----------

def clean(event: str, props: dict) -> tuple:
    """Keep a key only if this event allows it and its value passes its group rule. Never raises.

    An unknown event gives (None, {})."""
    if event not in EVENT_PROPS:
        return None, {}
    allowed = EVENT_PROPS[event]
    out = {}
    for k, v in (props or {}).items():
        if k not in allowed:
            continue
        if k in ENUMS:
            if isinstance(v, str) and v in ENUMS[k]:
                out[k] = v
        elif k in BOOLS:
            if isinstance(v, bool):
                out[k] = v
        elif k in RELEASE_KEYS:
            if isinstance(v, str):
                out[k] = v if v in RELEASES else "other"
    return event, out


def build(event: str, props: dict, cfg: dict | None = None) -> dict:
    if event not in EVENTS:
        raise ValueError(f"unknown telemetry event {event!r}")
    _, safe = clean(event, {**base_props(), **(props or {})})
    c = collector()
    safe.update({"$process_person_profile": False, "$geoip_disable": True,
                 "$lib": "frontier-orchestration", "schema": SCHEMA_VERSION})
    day = dt.datetime.now(dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return {"api_key": c.get("project_key", ""), "event": f"fo_{event}",
            "distinct_id": str(uuid.uuid4()),  # new per event, never stored or reused: events cannot be linked
            "properties": safe, "timestamp": day.isoformat()}  # the UTC day only


def setup_key(props: dict) -> str:
    """Canonical text of the setup content values: the same base as build(), minus the stable part."""
    _, safe = clean("setup", {**base_props(), **(props or {})})
    content = {k: v for k, v in safe.items() if k not in UNSCOPED}
    return json.dumps(content, sort_keys=True, separators=(",", ":"))


# ---------- audit log ----------

def _log_path() -> str:
    return os.path.join(fo_config.state_dir(), "telemetry-log.jsonl")


def audit(payload) -> dict:
    """Append one event to the local audit log under the audit lock and return it."""
    path = _log_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "w") as lock:  # one writer at a time: no lost entries
        deadline = time.monotonic() + AUDIT_LOCK_WAIT_S
        while True:  # bounded wait: telemetry must never stall a command
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("telemetry audit log is busy")
                time.sleep(0.02)
        shown = dict(payload, api_key="<public project key>")
        try:
            with open(path, encoding="utf-8") as f:
                lines = f.readlines()[-(LOG_KEEP - 1):]
        except OSError:
            lines = []
        lines.append(json.dumps(shown, sort_keys=True) + "\n")
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tlog-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.writelines(lines)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    return payload


def read_log(n: int = 20) -> list:
    try:
        with open(_log_path(), encoding="utf-8") as f:
            return [json.loads(x) for x in f.readlines()[-n:] if x.strip()]
    except (OSError, ValueError):
        return []


# ---------- send ----------

def debug_on() -> bool:
    return os.environ.get("FO_TELEMETRY_DEBUG", "").strip() not in ("", "0")


def record(event: str, props: dict, cfg: dict, mark: dict | None = None) -> str:
    """Send one event if telemetry is on. Never raises, never blocks. Returns what happened:
    dropped, debug, off, sent (handed to the sender; this never means delivered) or error.

    mark is for record_setup only: the sender writes it after a 2xx. It goes through stdin, never argv."""
    if event not in EVENTS:
        return "dropped"  # nothing printed, audited or sent
    try:
        if debug_on():
            payload = build(event, props, cfg)
            print("telemetry debug (not sent): " + json.dumps(dict(payload, api_key="<key>"), sort_keys=True),
                  file=sys.stderr)
            return "debug"
        remove_legacy_files()
        on, _ = status(cfg)
        if not on:
            return "off"
        payload = audit(build(event, props, cfg))  # raises when the log stays busy: then nothing is sent
        endpoint = collector()["endpoint"]
        sender = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fo_telemetry_send.py")
        args = [sys.executable, "-I", sender, endpoint]
        data = json.dumps(payload).encode()
        if mark is not None:
            # A fixed word only: the state path and text go through stdin. On Linux any local user
            # can read another process's argv.
            args.append("--mark")
            data = json.dumps({"body": data.decode("ascii"), "mark": mark}).encode()
        child = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True, close_fds=True)
        child.stdin.write(data)
        child.stdin.close()
        return "sent"
    except Exception:  # telemetry must never break a command
        return "error"


def record_setup(props: dict, cfg: dict) -> str:
    """Send fo_setup unless the collector already accepted the same values (host and fo_version
    are not compared). Never raises.

    Returns "unchanged" when nothing was sent, else what record() returned."""
    try:
        if debug_on():  # debug prints the event; it never reads or writes the state file
            return record("setup", props, cfg)
        path = os.path.join(fo_config.state_dir(), SETUP_STATE)
        key = setup_key(props)
        try:
            with open(path, encoding="utf-8") as f:
                state = json.load(f)
        except (OSError, ValueError):
            state = None
        if isinstance(state, dict) and state.get("schema") == SCHEMA_VERSION and state.get("last") == key:
            return "unchanged"  # nothing printed, audited or sent
        text = json.dumps({"schema": SCHEMA_VERSION, "last": key}, sort_keys=True)
        return record("setup", props, cfg, mark={"path": path, "text": text})
    except Exception:
        return "error"
