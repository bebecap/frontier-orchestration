"""policy: one fixed table of review knobs per profile, the round cap and the fix priority.

A profile is a name (cheap, fast or frontier) for one row of knobs in PROFILES. This module is the
only copy of that table: fo_config validates the `policy` section with it, fo_route caps the
model tier and the effort with it, fo_review sets its defaults and its fixed prompt blocks with it,
fo_lessons refuses a round above the cap with it, and fo.py prints it (`fo.py policy`) and sorts
reviewer findings with it (`fo.py triage`). The docs copy `markdown_table()`, and a test keeps
them equal.

The `policy` section of the config is never sent to the decision engine and never sent as
telemetry. It is a different thing from the free-text `policy` line of a task file, which the
engine reads.

This module imports no fo_* module, reads no file, starts no process and uses no network. Its
one output is notice(): a best-effort advisory line on stderr (for the off-roster warning, from a
daemon thread).
"""

from __future__ import annotations

import os
import re
import signal
import stat
import sys
import threading

SEVERITIES = ("blocker", "high", "medium", "low")  # high to low
ORIGINS = ("introduced", "pre-existing")
PROFILES_ORDER = ("cheap", "fast", "frontier")
DEFAULT_PROFILE = "frontier"
LOW_TIER_LINE = 0.50  # the same value as fo_route.STAKES_FLOOR (a test keeps them equal)
HIGH_STAKES = 0.80  # the second stakes line of the table; not fo_route.ACT_THRESHOLD
EFFORTS = ("low", "medium", "high")
MAX_ROUNDS_LIMIT = 50
MAX_ROUND = 9999  # the same value as fo_lessons.MAX_ROUND (a test keeps them equal)
DEFAULT_FIX_ORDER = ["introduced", "pre-existing"]

# None in a tier cap or an effort cap means "no cap".
PROFILES = {
    "cheap": {"tier_cap_low": "mid", "tier_cap_high": "frontier", "reviewers_two": 1,
              "reviewers_two_high": 2, "effort_cap": "medium", "effort_cap_high": "high",
              "review_timeout_s": 1800, "max_rounds": 3, "fix_floor": "high",
              "fix_order": list(DEFAULT_FIX_ORDER)},
    "fast": {"tier_cap_low": "mid", "tier_cap_high": "frontier", "reviewers_two": 2,
             "reviewers_two_high": 2, "effort_cap": "low", "effort_cap_high": "medium",
             "review_timeout_s": 900, "max_rounds": 3, "fix_floor": "high",
             "fix_order": list(DEFAULT_FIX_ORDER)},
    "frontier": {"tier_cap_low": None, "tier_cap_high": None, "reviewers_two": 2,
                 "reviewers_two_high": 2, "effort_cap": None, "effort_cap_high": None,
                 "review_timeout_s": 1800, "max_rounds": 6, "fix_floor": "medium",
                 "fix_order": list(DEFAULT_FIX_ORDER)},
}
KNOBS = ("tier_cap_low", "tier_cap_high", "reviewers_two", "reviewers_two_high", "effort_cap",
         "effort_cap_high", "review_timeout_s")
POLICY_KEYS = ("profile", "max_rounds", "fix_floor", "fix_order")

STOP_TEXT = ("STOP: round {n} is above the round cap {cap} (profile {profile}). Do not start another "
             "fix-and-review round. Choose one: ship with the residue listed in the run note; replace "
             "the mechanism instead of patching it; or ask the owner. To go on, pass --over-cap \"REASON\".")
LAST_ROUND_TEXT = ("last round: round {n} is the last fix round under the round cap {cap} (profile {profile}). "
                   "Only findings at {severities} reopen the gate; list the rest as residue.")
# With a run note (lessons run-round, review --run), the cap checks K: the fix rounds before round N
# plus 1 when the note proves that count (fo_lessons.cap_round), else N. K is the round that
# triage --round needs. One of the two lines below names it.
FIX_COUNT_TEXT = ("Fix rounds before round {n} in run {run}: {fixes} (rounds with a request_changes row or a "
                  "held finding); "
                  "the round cap {cap} counts only these, so this is fix round {k}; pass triage --round {k}.")
UNPROVEN_TEXT = ("Round {n} in run {run}: the run note does not prove the fix rounds before it ({why}), so the "
                 "round cap {cap} counts the round number; pass triage --round {n}. To count fix rounds, "
                 "record every reviewer row with lessons run-round and give --held on every approve row.")
# The marker at the start of a Note cell that only `lessons run-round --over-cap` writes. A row has an
# over-cap reason only when its Note starts with it: free text such as "over cap: ..." (also in a
# note from before the round cap existed) never counts as a reason.
OVER_CAP_MARK = "[fo:over-cap] "

# The block that fo.py review adds to every reviewer prompt (unless --no-labels). It is the only
# copy. It names the two label words only in lower case, so an echo of the block (or of any of its
# lines) has no line that triage reads as a label or as label-like (a test checks this).
LABELS_BLOCK = """---
Label your findings so that a script can sort them. The script reads only exact label lines.
A finding line has five parts, with " | " (space, pipe, space) between them:
1. the word finding, in upper case letters
2. the severity: blocker, high, medium or low
3. the origin: introduced (this change made it) or pre-existing (it was there before this change)
4. the file and the line number, as path:number (for example src/app.py:12)
5. a short title
The last line of the answer has two parts, with " | " between them: the word verdict, in upper
case letters, then approve or request_changes.
Write the severity, the origin, approve and request_changes in lower case.
Write each label line as plain text, one label per line, with no other text on it: no Markdown
table, list marker, bold, backticks or quote mark.
Use the two upper case words only at the start of a label line, never in a title or in other text."""

# The other fixed blocks that fo.py review adds. Each is the only copy, and none has a label word
# in upper case (a test checks this). fo_review appends them in one order: the packet, the residue
# (--residue FILE), the fix scope (--scope fix), the severity scale and LABELS_BLOCK, so the "last
# line of the answer" sentence stays last. SEVERITY_BLOCK and LABELS_BLOCK come with --labels.
# The blocks go to reviewers of any project, so they use generic words: the packet names the
# project's own safety rules. PROTECTED is one phrase for the defects that a fix round and the
# residue list never hide, so the two blocks cannot disagree.
PROTECTED = ("a defect that relaxes a safety rule that the packet names (for example independence, a refusal "
             "or an escalation that must happen, a round cap, telemetry or privacy), passes a limit that the "
             "project sets, or sends data that must not be sent")

SEVERITY_BLOCK = """---
Use this severity scale in every round.
high: a real user loses work, data or a real blocker; a safety rule that the packet names is
relaxed; a limit that the project sets is passed with no reason; data is sent that must not be
sent; or a normal command crashes or corrupts state.
A defect that needs a contrived config, which the owner must write by hand and which hurts only
the owner, is at most medium."""

SCOPE_FIX_BLOCK = """---
This is a fix round. Review the fix diff that the packet names and the closure list (the earlier
findings that the fix says it closes). Each item of the closure list starts with its earlier
severity. For each item, say in prose if the fix closes it. Do not search for other defects
outside the fix diff.
The closure rule comes first and stands apart from the origin rules below. It wins over the
residue list, the severity scale and the origin rules: report each item of the closure list that
the fix does not close again, with the severity written at the start of the item and the origin
introduced, wherever its line is. This is also true when the item is a defect of origin rule 1,
and when the residue list names the item.
Give every other finding its origin with the first of these rules that applies. They come before
the origin words of the label block.
1. The origin of """ + PROTECTED + """ is introduced, wherever it is.
2. A defect in the fix diff: the origin introduced.
3. A defect that is not on the closure list and not in the fix diff: the origin pre-existing."""

RESIDUE_HEAD = """---
Known residue, out of scope. The owner knows each item below and accepts it for this change.
Do not report an item below again, unless this change makes it worse.
The safety rules come first: always report """ + PROTECTED + """, also when an item below names it."""

SEV_RANK = {s: len(SEVERITIES) - 1 - i for i, s in enumerate(SEVERITIES)}  # blocker 3 ... low 0
EFFORT_RANK = {e: i for i, e in enumerate(EFFORTS)}
TIER_RANK = {"top": 4, "frontier": 3, "mid": 2, "small": 1, "judge": 0}  # the fo_route ranks


# ---------- validation (fo_config uses these) ----------

# Each check reads the JSON type first, then the value: a stored value of a wrong type (a list, an
# object, a number) gives the field's own words, never a TypeError.

def profile_problem(v):
    if v is None or (isinstance(v, str) and v in PROFILES):
        return None
    return f"policy.profile must be cheap, fast or frontier, not {str(repr(v))[:40]}"


def max_rounds_problem(v):
    if v is None or (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= MAX_ROUNDS_LIMIT):
        return None
    return f"policy.max_rounds must be a whole number from 1 to {MAX_ROUNDS_LIMIT}, or null for the profile default"


def fix_floor_problem(v):
    if v is None or (isinstance(v, str) and v in SEVERITIES):
        return None
    return "policy.fix_floor must be blocker, high, medium or low, or null for the profile default"


def fix_order_problem(v):
    if v is None or (isinstance(v, list) and all(isinstance(x, str) for x in v) and len(v) == len(ORIGINS)
                     and sorted(v) == sorted(ORIGINS)):
        return None
    return "policy.fix_order must list introduced and pre-existing, each once, or be null"


def section_problem(section) -> str | None:
    """None when the `policy` section of a config is valid; else the first reason."""
    if section is None:
        return None
    if not isinstance(section, dict):
        return f"policy must be a JSON object, not {type(section).__name__}"
    for key in section:
        if key not in POLICY_KEYS:
            return f"policy.{str(key)[:40]} is not a known key; see fo.py policy"
    for key, check in (("profile", profile_problem), ("max_rounds", max_rounds_problem),
                       ("fix_floor", fix_floor_problem), ("fix_order", fix_order_problem)):
        why = check(section.get(key))
        if why:
            return why
    return None


def flag_profile_problem(v, flag: str = "--profile"):
    """The words for a bad --profile value on the command line."""
    return None if v is None or v in PROFILES else f"{flag} must be cheap, fast or frontier"


class PolicyError(ValueError):
    """A bad FO_PROFILE. fo.py prints it as a config error (exit 1) before any work or event."""


# ---------- the policy in effect ----------

def env_profile(env):
    """The FO_PROFILE value (lower case), or None when it is not set or blank. PolicyError when
    it names no profile."""
    value = str((env or {}).get("FO_PROFILE", "") or "").strip().lower()
    if not value:
        return None
    if value not in PROFILES:
        raise PolicyError(f"FO_PROFILE must be cheap, fast or frontier, not {value[:40]!r}")
    return value


def resolve(cfg: dict, env=None, flag=None) -> dict:
    """The policy in effect. Order for the profile: the flag, then FO_PROFILE, then the config
    file, then the default. A knob set in the config (max_rounds, fix_floor, fix_order) wins over
    the profile's own value.

    `cfg` is what fo_config.load() returned. Everything comes from that one read of the config
    file: the knobs from its `policy` section, and the profile's source from `cfg.file` (the file
    as read for it). A plain dict without `file` counts as the file itself. A bad FO_PROFILE is an
    error only when no flag is given (PolicyError)."""
    section = (cfg or {}).get("policy")
    section = section if isinstance(section, dict) else {}
    stored = getattr(cfg, "file", cfg) or {}
    stored = stored.get("policy") if isinstance(stored.get("policy"), dict) else {}
    if flag is not None:
        profile, source = flag, "flag"
    elif env_profile(env) is not None:
        profile, source = env_profile(env), "env"
    elif stored.get("profile") is not None:
        profile, source = stored["profile"], "config"
    else:
        profile, source = section.get("profile") or DEFAULT_PROFILE, "default"
    if profile not in PROFILES:  # fo_config.validate refuses this first; a direct caller gets the same words
        raise PolicyError(profile_problem(profile))
    row = PROFILES[profile]
    out = {"profile": profile, "source": source, "knobs": {k: row[k] for k in KNOBS}}
    for key in ("max_rounds", "fix_floor", "fix_order"):
        value = section.get(key)
        out[key] = list(value) if isinstance(value, list) else value
        out[key + "_source"] = "config"
        if value is None:
            out[key] = list(row[key]) if isinstance(row[key], list) else row[key]
            out[key + "_source"] = "profile"
    out["last_round_floor"] = stricter(out["fix_floor"], "high")
    out["severities"] = list(SEVERITIES)
    out["stakes_lines"] = [LOW_TIER_LINE, HIGH_STAKES]
    # Key order of the JSON form (3.7): move the late keys after their partners.
    order = ("profile", "source", "knobs", "max_rounds", "max_rounds_source", "fix_floor", "fix_floor_source",
             "last_round_floor", "fix_order", "fix_order_source", "severities", "stakes_lines")
    return {k: out[k] for k in order}


def stricter(a: str, b: str) -> str:
    """The floor that fixes fewer findings: the higher severity."""
    return a if SEV_RANK[a] >= SEV_RANK[b] else b


# ---------- route ----------

def tier_cap(policy: dict, stakes: float):
    """The highest tier name allowed for a task with these stakes, or None (no cap)."""
    k = policy["knobs"]
    return k["tier_cap_low"] if stakes < LOW_TIER_LINE else k["tier_cap_high"]


def cap_candidates(cands: list, tier_of, cap_rank: int) -> tuple:
    """(kept, removed, guard_used). Keeps the candidates at or below cap_rank. The judge (tier
    `judge`, rank 0) is the cheapest lane, for a fully code-verifiable typed judgment, so it is
    within every cap. A cap never leaves a task with no candidate: when it would, the candidates
    of the lowest tier are kept instead (the guard). Only members of `cands` are ever returned, so
    a candidate that the independence filter dropped can never come back."""
    ranks = [tier_of(c) for c in cands]  # once per candidate: the guard is linear, not quadratic
    keep = [r <= cap_rank for r in ranks]
    guard = not any(keep) and bool(cands)
    if guard:
        low = min(ranks)
        keep = [r == low for r in ranks]
    return [c for c, k in zip(cands, keep) if k], [c for c, k in zip(cands, keep) if not k], guard


def cap_effort(effort, stakes: float, policy: dict):
    """The effort after the profile's cap. None (a REJECT) stays None; no cap returns `effort`."""
    if effort is None:
        return None
    k = policy["knobs"]
    cap = k["effort_cap_high"] if stakes >= HIGH_STAKES else k["effort_cap"]
    if cap is None or effort not in EFFORT_RANK:
        return effort
    return effort if EFFORT_RANK[effort] <= EFFORT_RANK[cap] else cap


def reviewers_for(review, stakes: float, policy: dict):
    """How many reviewers the profile asks for: 0 for tests, 1 for one, the profile count for two."""
    if review is None:
        return None
    if review == "tests":
        return 0
    if review == "one":
        return 1
    k = policy["knobs"]
    return k["reviewers_two_high"] if stakes >= HIGH_STAKES else k["reviewers_two"]


# ---------- rounds ----------

def parse_round(raw):
    """A round number written as plain digits, 1 to MAX_ROUND, or None."""
    raw = (raw or "").strip()
    if not re.fullmatch(r"[0-9]{1,7}", raw, re.ASCII):
        return None
    v = int(raw)
    return v if 1 <= v <= MAX_ROUND else None


def round_check(n: int, policy: dict) -> str:
    cap = policy["max_rounds"]
    return "over" if n > cap else "last" if n == cap else "under"


def stop_text(n: int, policy: dict) -> str:
    return STOP_TEXT.format(n=n, cap=policy["max_rounds"], profile=policy["profile"])


def fix_count_text(n: int, run: str, fixes: int, cap: int) -> str:
    return FIX_COUNT_TEXT.format(n=n, run=run, fixes=fixes, cap=cap, k=fixes + 1)


def count_text(n: int, run: str, k: int, why, cap: int) -> str:
    """The line that names K for round n (fo_lessons.cap_round gives k and why)."""
    if why:
        return UNPROVEN_TEXT.format(n=n, run=run, why=why, cap=cap)
    return fix_count_text(n, run, k - 1, cap)


def _write(fd: int, data: bytes) -> None:
    try:
        os.write(fd, data)
    except OSError:
        pass


def notice(text: str, wait: bool = True) -> None:
    """Write advisory lines to stderr, best effort: an error from stderr (closed at start, a broken
    pipe) never changes the result, and the text never goes to stdout. The text goes to the file
    with one os.write after a flush of the earlier lines, so a failed write leaves nothing for the
    flush at exit. wait=False (the off-roster warning): when stderr is not a regular file (a pipe
    that another writer can fill), the write runs in a daemon thread that nobody joins, so it can
    never hold up the caller; the text can then come late or be lost. The thread touches only the
    file descriptor, never the stream object, and it blocks every signal."""
    s = sys.stderr
    if s is None:  # stderr was closed at start: print() would write to stdout
        return
    try:
        try:
            fd = s.fileno()
        except (AttributeError, OSError, ValueError):  # a stream with no file under it
            s.write(text + "\n")
            return
        data = (text + "\n").encode("utf-8", "replace")
        if not wait and not stat.S_ISREG(os.fstat(fd).st_mode):
            # The thread starts with every signal blocked, so Ctrl-C or SIGTERM never lands in it
            # while the caller holds them around Popen (it inherits this mask).
            old = signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals())
            try:
                threading.Thread(target=_write, args=(fd, data), daemon=True).start()
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, old)
            return
        s.flush()  # keep the order of the earlier lines
        os.write(fd, data)
    except Exception:
        pass


def last_round_text(n: int, policy: dict) -> str:
    """The notice of the last round. It names the severities at or above the floor of the last
    round (the stricter of the configured floor and high): "blocker or high", or "blocker"."""
    floor = stricter(policy["fix_floor"], "high")
    return LAST_ROUND_TEXT.format(n=n, cap=policy["max_rounds"], profile=policy["profile"],
                                  severities=" or ".join(SEVERITIES[:SEVERITIES.index(floor) + 1]))


# ---------- fix priority ----------

def effective_floor(policy: dict, round_n=None) -> str:
    """The fix floor of a round. On the last round (and above it) it is the stricter of the
    configured floor and high: the last round never fixes more than the rounds before it."""
    floor = policy["fix_floor"]
    if round_n is not None and round_n >= policy["max_rounds"]:
        return stricter(floor, "high")
    return floor


def list_of(severity: str, origin: str, floor: str) -> str:
    """The one rule for a labelled finding: "fix_now", "owner_decision" or "deferred". A
    pre-existing finding (not caused by this change) never reopens the gate: at blocker or high
    it goes to the owner, else it is deferred."""
    if origin == "pre-existing":
        return "owner_decision" if SEV_RANK[severity] >= SEV_RANK["high"] else "deferred"
    return "fix_now" if SEV_RANK[severity] >= SEV_RANK[floor] else "deferred"


# ---------- triage ----------

# The grammar (ruling R1'). Lines come from str.splitlines(), and each line is read after strip()
# only: no other character is removed, changed or folded. A line is an exact finding, an exact
# verdict, label-like or prose. The location is the exact text: `app.py:01` and `app.py:1` are two.
_FINDING = re.compile(r"FINDING \| (blocker|high|medium|low) \| (introduced|pre-existing) \| (\S+):([0-9]+) \| (\S.*)")
VERDICT_LINES = {"VERDICT | approve": "approve", "VERDICT | request_changes": "request_changes"}
LABEL_WORDS = ("FINDING", "VERDICT")  # upper case, anywhere in a line: such a line is a label or label-like
QUOTE_LIMIT = 200
LABEL_LIKE = "{n} line(s) look like labels but are not exact: read the answer"
BACKSTOP = "request_changes with no labelled finding at or above the floor: read the answer"


def printable(s: str) -> str:
    """Text from an answer file, safe to print: no control character can move the cursor."""
    return "".join(c if c.isprintable() else "?" for c in str(s))


def unlabelled(reviewer: str, reason: str, text=None) -> dict:
    item = {"severity": None, "origin": None, "file": None, "line": None, "title": None, "titles": None,
            "reviewers": [reviewer], "unlabelled": True, "reason": reason}
    if text is not None:  # the quoted line: control characters removed, cut to QUOTE_LIMIT
        item["text"] = "".join(c for c in text if c.isprintable())[:QUOTE_LIMIT]
    return item


def parse_answer(text: str, reviewer: str) -> tuple:
    """(findings, label-like lines, verdict) of one answer text. An exact finding line becomes a
    finding; any other line with FINDING or VERDICT in it is label-like and is never parsed; all
    other lines are prose. The verdict is approve only when there is an exact verdict line, every
    exact verdict line is approve, and no line is label-like."""
    findings, odd, verdicts = [], [], []
    for line in (raw.strip() for raw in text.splitlines()):
        m = _FINDING.fullmatch(line)
        if line in VERDICT_LINES:
            verdicts.append(VERDICT_LINES[line])
        elif m and not any(w in m.group(5) for w in LABEL_WORDS):
            findings.append({"severity": m.group(1), "origin": m.group(2), "file": m.group(3),
                             "line": m.group(4), "title": m.group(5), "reviewer": reviewer})
        elif any(w in line for w in LABEL_WORDS):
            odd.append(line)
    verdict = "approve" if verdicts and not odd and set(verdicts) == {"approve"} else "request_changes"
    return findings, odd, verdict


def merge(findings: list) -> list:
    """One item per (file, line, origin): different origins stay apart. Severity: the highest that
    one reviewer gave for that origin. Titles: every distinct title, highest severity first;
    `title` is the first of them."""
    groups = {}
    for f in findings:
        groups.setdefault((f["file"], f["line"], f["origin"]), []).append(f)
    out = []
    for (file, line, origin), fs in groups.items():
        titles, reviewers = [], []
        for f in sorted(fs, key=lambda f: -SEV_RANK[f["severity"]]):  # stable: input order inside a severity
            titles += [] if f["title"] in titles else [f["title"]]
        for f in fs:
            reviewers += [] if f["reviewer"] in reviewers else [f["reviewer"]]
        top = max(fs, key=lambda f: SEV_RANK[f["severity"]])
        out.append({"severity": top["severity"], "origin": origin, "file": file, "line": line,
                    "title": titles[0], "titles": titles, "reviewers": reviewers, "unlabelled": False,
                    "reason": None})
    return out


def triage(files: list, policy: dict, round_n=None) -> dict:
    """Three lists: fix now, owner decision and deferred. `files`: [{"file", "reviewer", "read",
    "text", "reason"}]. Fails closed: a file that cannot be read, a file with label-like lines (one
    item per file), and a request_changes answer that gives no fix-now item of its own (the
    backstop) each put an unlabelled item at the top of fix now."""
    floor = effective_floor(policy, round_n)
    order = policy["fix_order"]
    rows, found, odd = [], [], []
    for f in files:
        if not f["read"]:
            odd.append(unlabelled(f["reviewer"], f"cannot read: {f['reason']}"))
            rows.append({"file": f["file"], "reviewer": f["reviewer"], "read": False, "verdict": None,
                         "findings": 0, "unlabelled": 1})
            continue
        fs, odd_lines, verdict = parse_answer(f["text"], f["reviewer"])
        bad = [unlabelled(f["reviewer"], LABEL_LIKE.format(n=len(odd_lines)), odd_lines[0])] if odd_lines else []
        if verdict == "request_changes" and not bad and \
                not any(list_of(x["severity"], x["origin"], floor) == "fix_now" for x in fs):
            bad.append(unlabelled(f["reviewer"], BACKSTOP))
        found += fs
        odd += bad
        rows.append({"file": f["file"], "reviewer": f["reviewer"], "read": True, "verdict": verdict,
                     "findings": len(fs), "unlabelled": len(bad)})
    lists = {"fix_now": [], "owner_decision": [], "deferred": []}
    for i in sorted(merge(found), key=lambda i: (order.index(i["origin"]), -SEV_RANK[i["severity"]],
                                                 i["file"], i["line"])):
        lists[list_of(i["severity"], i["origin"], floor)].append(i)
    cap = policy["max_rounds"]
    return {"profile": policy["profile"], "source": policy["source"], "round": round_n, "max_rounds": cap,
            "last_round": round_n is not None and round_n == cap,
            "over_cap": round_n is not None and round_n > cap,
            "fix_floor": floor, "fix_order": list(order), "files": rows,
            "fix_now": odd + lists["fix_now"], "owner_decision": lists["owner_decision"],
            "deferred": lists["deferred"], "unlabelled": len(odd),
            "all_read": all(r["read"] for r in rows)}


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _item_line(n: int, i: dict) -> str:
    if i["unlabelled"]:
        text = f': "{i["text"]}"' if i.get("text") else ""
        return f"  {n}. unlabelled  {printable(i['reviewers'][0])}: {i['reason']}{text}"
    head = (f"  {n}. {i['severity']} {i['origin']} {printable(i['file'])}:{i['line']}  {printable(i['title'])}"
            f"  [{', '.join(printable(r) for r in i['reviewers'])}]")
    return "\n".join([head] + [f"       also: {printable(t)}" for t in i["titles"][1:]])


def render_triage(r: dict) -> str:
    head = f"triage: {plural(len(r['files']), 'answer file')}"
    if r["round"] is not None:
        head += f", round {r['round']} of {r['max_rounds']}"
        head += " (last round)" if r["last_round"] else " (over the cap)" if r["over_cap"] else ""
    head += f", profile {r['profile']} ({r['source']}), fix floor {r['fix_floor']}"
    lines = [head]
    for key, label in (("fix_now", "fix now"), ("owner_decision", "owner decision"), ("deferred", "deferred")):
        lines.append(f"{label} ({len(r[key])}):")
        lines += [_item_line(n, i) for n, i in enumerate(r[key], 1)]
    k = r["unlabelled"]
    if k:
        one = k == 1
        lines.append(f"note: {plural(k, 'unlabelled item')} {'is' if one else 'are'} in fix now: read "
                     f"{'it' if one else 'them'} in the answer file and label {'it' if one else 'them'} by hand.")
    return "\n".join(lines)


# ---------- text forms ----------

def _with_high(base, high, show=str) -> str:
    text = "none" if base is None else show(base)
    if high != base:
        text += f" ({'none' if high is None else show(high)} when stakes >= {HIGH_STAKES:.2f})"
    return text


def reviewers_text(knobs: dict) -> str:
    return _with_high(knobs["reviewers_two"], knobs["reviewers_two_high"])


def render_policy(p: dict) -> str:
    k = p["knobs"]
    src = {"profile": "profile default", "config": "config"}
    return "\n".join([
        f"policy: profile {p['profile']} (from {p['source']})",
        f"  highest tier when stakes < {LOW_TIER_LINE:.2f}: {k['tier_cap_low'] or 'any'}",
        f"  highest tier when stakes >= {LOW_TIER_LINE:.2f}: {k['tier_cap_high'] or 'any'}",
        f"  reviewers when the route says two: {reviewers_text(k)}",
        f"  effort cap: {_with_high(k['effort_cap'], k['effort_cap_high'])}",
        f"  review timeout: {k['review_timeout_s']} s",
        f"  max rounds: {p['max_rounds']} ({src[p['max_rounds_source']]})",
        f"  fix floor: {p['fix_floor']} ({src[p['fix_floor_source']]}); on the last round: {p['last_round_floor']}",
        f"  list order: {', '.join(p['fix_order'])}; then {', '.join(SEVERITIES)}"
        + ("" if p["fix_order_source"] == "profile" else " (config)"),
        "  pre-existing findings: never fixed in the loop; blocker or high go to the owner (owner decision)",
        "  FO_PROFILE applies on top of the config file; fo.py config get and show do not show it",
        "next: pass --round N to fo.py review; run fo.py triage on the answers",
    ])


def route_line(p: dict) -> str:
    k = p["knobs"]
    n, high = k["reviewers_two"], k["reviewers_two_high"]
    extra = f" ({high} when stakes >= {HIGH_STAKES:.2f})" if high != n else ""
    return (f"policy: profile {p['profile']} ({p['source']}); review two = {plural(n, 'reviewer')}{extra}; "
            f"max rounds {p['max_rounds']}; fix floor {p['fix_floor']}")


def summary_line(p: dict) -> str:
    src = {"profile": "profile default", "config": "config"}
    return (f"policy: profile {p['profile']} ({p['source']}), max rounds {p['max_rounds']} "
            f"({src[p['max_rounds_source']]}), fix floor {p['fix_floor']} ({src[p['fix_floor_source']]})")


def markdown_table() -> str:
    """The profile table as the docs show it. A test keeps the docs equal to this text."""
    rows = [
        ("highest tier when stakes < 0.50", lambda r: r["tier_cap_low"] or "any"),
        ("highest tier when stakes >= 0.50", lambda r: r["tier_cap_high"] or "any"),
        ("reviewers when the route says `two`", reviewers_text),
        ("effort cap", lambda r: _with_high(r["effort_cap"], r["effort_cap_high"])),
        ("review timeout default (seconds)", lambda r: str(r["review_timeout_s"])),
        ("`max_rounds` default", lambda r: str(r["max_rounds"])),
        ("`fix_floor` default", lambda r: r["fix_floor"]),
        ("`fix_order` default", lambda r: ", ".join(r["fix_order"])),
    ]
    out = ["| knob | " + " | ".join(PROFILES_ORDER) + " |", "|---" * (len(PROFILES_ORDER) + 1) + "|"]
    for label, cell in rows:
        out.append(f"| {label} | " + " | ".join(cell(PROFILES[p]) for p in PROFILES_ORDER) + " |")
    return "\n".join(out)
