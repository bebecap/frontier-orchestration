"""policy: one fixed table of review knobs per profile, the round cap and the fix priority.

A profile is a name (cheap, fast or frontier) for one row of knobs in PROFILES. This module is the
only copy of that table: fo_config validates the `policy` section with it, fo_route caps the
model tier and the effort with it, fo_review sets its defaults and the label block with it,
fo_lessons refuses a round above the cap with it, and fo.py prints it (`fo.py policy`) and sorts
reviewer findings with it (`fo.py triage`). The docs copy `markdown_table()`, and a test keeps
them equal.

The `policy` section of the config is never sent to the decision engine and never sent as
telemetry. It is a different thing from the free-text `policy` line of a task file, which the
engine reads.

This module imports no fo_* module, reads no file, starts no process and uses no network.
"""

from __future__ import annotations

import re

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
LAST_ROUND_TEXT = ("last round: round {n} is the round cap {cap} (profile {profile}). Only findings at "
                   "blocker or high reopen the gate; list the rest as residue.")
OVER_CAP_PREFIX = "over cap: "

# The block that fo.py review adds to every reviewer prompt (unless --no-labels). It is the only
# copy. Triage ignores its template line; any other line of it that an answer repeats is unlabelled.
LABELS_BLOCK = """---
Label every finding. Write one line per finding, in exactly this form:
FINDING | <severity> | <origin> | <file>:<line> | <title>
severity: blocker, high, medium or low.
origin: introduced (this change made it) or pre-existing (it was there before this change).
After the findings, write one last line, `VERDICT | approve` or `VERDICT | request_changes`.
Do not write the word FINDING or VERDICT on any other line."""
TEMPLATE_LINES = ("FINDING | <severity> | <origin> | <file>:<line> | <title>",)

SEV_RANK = {s: len(SEVERITIES) - 1 - i for i, s in enumerate(SEVERITIES)}  # blocker 3 ... low 0
EFFORT_RANK = {e: i for i, e in enumerate(EFFORTS)}
TIER_RANK = {"top": 4, "frontier": 3, "mid": 2, "small": 1, "judge": 0}  # the fo_route ranks


# ---------- validation (fo_config uses these) ----------

def profile_problem(v):
    if v is None or v in PROFILES:
        return None
    return f"policy.profile must be cheap, fast or frontier, not {str(repr(v))[:40]}"


def max_rounds_problem(v):
    if v is None or (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= MAX_ROUNDS_LIMIT):
        return None
    return f"policy.max_rounds must be a whole number from 1 to {MAX_ROUNDS_LIMIT}, or null for the profile default"


def fix_floor_problem(v):
    if v is None or v in SEVERITIES:
        return None
    return "policy.fix_floor must be blocker, high, medium or low, or null for the profile default"


def fix_order_problem(v):
    if v is None or (isinstance(v, list) and len(v) == len(ORIGINS) and sorted(v) == sorted(ORIGINS)):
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


def flag_value_problem(name: str, value):
    """The words for a missing value of a policy flag (--profile, --round, --over-cap, --max-rounds,
    --fix-floor): a blank value, or the next flag (`--over-cap --json`) read as the value."""
    if value is None:
        return None
    if not str(value).strip() or str(value).startswith("--"):
        return f"{name} needs a value"
    return None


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
    section = (cfg or {}).get("policy") or {}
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
    """(kept, removed, guard_used). Keeps the candidates at or below cap_rank. A cap never leaves a
    task with no model that does work (tier above 0): when it would, the candidates of the lowest
    tier above 0 are kept instead (the guard). Only members of `cands` are ever returned, so a
    candidate that the independence filter dropped can never come back."""
    kept = [c for c in cands if tier_of(c) <= cap_rank]
    guard = False
    if not any(tier_of(c) > 0 for c in kept) and any(tier_of(c) > 0 for c in cands):
        low = min(tier_of(c) for c in cands if tier_of(c) > 0)
        kept = [c for c in cands if tier_of(c) in (0, low)]
        guard = True
    removed = [c for c in cands if c not in kept]
    return kept, removed, guard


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


def last_round_text(n: int, policy: dict) -> str:
    return LAST_ROUND_TEXT.format(n=n, cap=policy["max_rounds"], profile=policy["profile"])


# ---------- fix priority ----------

def effective_floor(policy: dict, round_n=None) -> str:
    """The fix floor of a round. On the last round (and above it) it is the stricter of the
    configured floor and high: the last round never fixes more than the rounds before it."""
    floor = policy["fix_floor"]
    if round_n is not None and round_n >= policy["max_rounds"]:
        return stricter(floor, "high")
    return floor


def fixes_now(severity: str, origin: str, floor: str) -> bool:
    """True when a finding is fixed in this loop; False when it is deferred to the residue list.
    A pre-existing finding (not caused by this change) is fixed only at blocker or high."""
    if SEV_RANK[severity] < SEV_RANK[floor]:
        return False
    return origin == "introduced" or SEV_RANK[severity] >= SEV_RANK["high"]


# ---------- triage ----------

# Markdown around a line: quote marks, list markers, check boxes, headings, a table row's first
# pipe, bold or italic marks and backticks.
_LEAD = re.compile(r"^(?:>+\s*|[-*+]\s+|\[[ xX]\]\s*|[0-9]{1,3}[.)]\s+|#{1,6}\s+|\|\s*|[*_]+|`+\s*)+")
_EMPHASIS = "*_` "
# The two label words, in any case, with any Markdown around them. A line that has one of them
# must be exactly one complete label line; anything else goes to fix now (fail closed).
_TOKEN = re.compile(r"(?i)(?<![a-z0-9])(findings?|verdicts?)(?![a-z0-9])")
_VERDICT_FORM = re.compile(r"(?i)^verdict[*_`]*\s*\|\s*[*_`]*(approve|request_changes)[*_`]*\s*$")
_REQUEST_CHANGES = re.compile(r"(?i)request[\s_-]*changes")
# A finding written without the label form: a severity word, then a colon or a pipe.
_SEVERITY_LEAD = re.compile(r"(?i)^[\[(]?(blocker|critical|high|major|medium|minor|low)[\])*_`]*\s*[:|]")
_LOCATION = re.compile(r"^(?P<file>[^\s:][^:]*?):(?P<line>[1-9][0-9]{0,6})$")


def printable(s: str) -> str:
    """Text from an answer file, safe to print: no control character can move the cursor."""
    return "".join(c if c.isprintable() else "?" for c in str(s))


def normalise(line: str) -> str:
    """One answer line without the Markdown around it (see _LEAD), its last backticks and, in a
    table row, the last pipe."""
    t = line.strip()
    row = t.startswith("|")
    t = _LEAD.sub("", t).strip().strip("`").strip()
    return t[:-1].rstrip() if row and t.endswith("|") else t


def unlabelled(reviewer: str, reason: str, text=None) -> dict:
    item = {"severity": None, "origin": None, "file": None, "line": None, "title": None, "titles": None,
            "reviewers": [reviewer], "unlabelled": True, "reason": reason}
    if text is not None:
        item["text"] = printable(text)[:200]
    return item


def parse_finding(line: str):
    """(finding fields, None) or (None, the name of the first cell that does not parse)."""
    cells = [c.strip() for c in line.split("|", 4)]
    if len(cells) != 5 or cells[0].strip(_EMPHASIS).upper() != "FINDING":
        return None, "form"
    severity, origin = cells[1].lower(), cells[2].lower()
    if severity not in SEVERITIES:
        return None, "severity"
    if origin not in ORIGINS:
        return None, "origin"
    loc = cells[3].strip("`").strip()
    if loc.startswith("./"):
        loc = loc[2:]
    m = _LOCATION.match(loc)
    if not m:
        return None, "location"
    title = cells[4].strip()
    if not title:
        return None, "title"
    return {"severity": severity, "origin": origin, "file": m.group("file"), "line": int(m.group("line")),
            "title": title}, None


def parse_answer(text: str, reviewer: str) -> tuple:
    """(findings, unlabelled items, verdict or None) of one answer text, line by line.

    The rule is structural. A line that has the word FINDING or VERDICT (any case, any Markdown
    around it) is either exactly one complete label line, or it is an unlabelled item. A line that
    starts with a severity word and a colon or a pipe is a finding outside the label form, so it
    is unlabelled too. Any VERDICT word on a line that says request_changes makes the verdict
    request_changes, also when that line does not parse."""
    findings, bad, verdicts = [], [], []
    for raw in text.splitlines():
        line = normalise(raw)
        if not line or line in TEMPLATE_LINES:
            continue
        words = [m.group(1).lower() for m in _TOKEN.finditer(line)]
        if not words:
            if _SEVERITY_LEAD.match(line):
                bad.append(unlabelled(reviewer, "a severity outside a FINDING line", line))
            continue
        if any(w.startswith("verdict") for w in words) and _REQUEST_CHANGES.search(line):
            verdicts.append("request_changes")
        if words == ["finding"]:
            f, cell = parse_finding(line)
            if f is not None:
                findings.append({**f, "reviewer": reviewer})
            else:
                bad.append(unlabelled(reviewer, f"FINDING line does not parse: {cell}", line))
        elif words == ["verdict"] and _VERDICT_FORM.match(line):
            verdicts.append(_VERDICT_FORM.match(line).group(1).lower())
        elif len(words) > 1:
            bad.append(unlabelled(reviewer, "more than one FINDING or VERDICT on one line", line))
        elif words[0].startswith("finding"):
            bad.append(unlabelled(reviewer, "FINDING line does not parse: form", line))
        else:
            bad.append(unlabelled(reviewer, "VERDICT line does not parse", line))
    verdict = None
    if verdicts:  # two verdicts that do not agree are request_changes
        verdict = "request_changes" if "request_changes" in verdicts else "approve"
    return findings, bad, verdict


def merge(findings: list) -> list:
    """One item per (file, line). Severity: the highest. Origin: introduced when any reviewer says
    so (the stricter fix rule applies). Titles: every distinct title, highest severity first, so
    two different defects at one line both stay visible; `title` is the first of them."""
    groups = {}
    for f in findings:
        groups.setdefault((f["file"], f["line"]), []).append(f)
    out = []
    for (file, line), fs in groups.items():
        top = max(SEV_RANK[f["severity"]] for f in fs)
        titles, reviewers = [], []
        for f in sorted(fs, key=lambda f: -SEV_RANK[f["severity"]]):  # stable: input order inside a severity
            if f["title"] not in titles:
                titles.append(f["title"])
        for f in fs:
            if f["reviewer"] not in reviewers:
                reviewers.append(f["reviewer"])
        out.append({"severity": SEVERITIES[len(SEVERITIES) - 1 - top],
                    "origin": "introduced" if any(f["origin"] == "introduced" for f in fs) else "pre-existing",
                    "file": file, "line": line, "title": titles[0], "titles": titles, "reviewers": reviewers,
                    "unlabelled": False, "reason": None})
    return out


def triage(files: list, policy: dict, round_n=None) -> dict:
    """Two lists in fix order. `files`: [{"file", "reviewer", "read", "text", "reason"}]. Fails
    closed: what does not parse goes to `fix now` as unlabelled, at the top."""
    floor = effective_floor(policy, round_n)
    order = policy["fix_order"]
    rows, found, odd = [], [], []
    for f in files:
        if not f["read"]:
            item = unlabelled(f["reviewer"], f"cannot read: {f['reason']}")
            odd.append(item)
            rows.append({"file": f["file"], "reviewer": f["reviewer"], "read": False, "verdict": None,
                         "findings": 0, "unlabelled": 1})
            continue
        fs, bad, verdict = parse_answer(f["text"], f["reviewer"])
        if verdict is None:
            bad.append(unlabelled(f["reviewer"], "no VERDICT line"))
        elif verdict == "request_changes" and not fs and not bad:
            bad.append(unlabelled(f["reviewer"], "request_changes with no FINDING line"))
        found += fs
        odd += bad
        rows.append({"file": f["file"], "reviewer": f["reviewer"], "read": True, "verdict": verdict,
                     "findings": len(fs), "unlabelled": len(bad)})
    items = merge(found)

    def key(i):
        return (order.index(i["origin"]), -SEV_RANK[i["severity"]], i["file"], i["line"])

    now = sorted((i for i in items if fixes_now(i["severity"], i["origin"], floor)), key=key)
    later = sorted((i for i in items if not fixes_now(i["severity"], i["origin"], floor)), key=key)
    cap = policy["max_rounds"]
    return {"profile": policy["profile"], "source": policy["source"], "round": round_n, "max_rounds": cap,
            "last_round": round_n is not None and round_n == cap,
            "over_cap": round_n is not None and round_n > cap,
            "fix_floor": floor, "fix_order": list(order), "files": rows,
            "fix_now": odd + now, "deferred": later, "unlabelled": len(odd),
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
    lines = [head, f"fix now ({len(r['fix_now'])}):"]
    lines += [_item_line(n, i) for n, i in enumerate(r["fix_now"], 1)]
    lines.append(f"deferred ({len(r['deferred'])}):")
    lines += [_item_line(n, i) for n, i in enumerate(r["deferred"], 1)]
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
        f"  fix order: {', '.join(p['fix_order'])}; then {', '.join(SEVERITIES)}"
        + ("" if p["fix_order_source"] == "profile" else " (config)"),
        "  pre-existing findings: fixed in the loop only at blocker or high",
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
