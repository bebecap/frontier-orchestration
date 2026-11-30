"""Learning ledger for frontier-orchestration: one Markdown note per lesson and per run.

The ledger is a plain folder (Obsidian-compatible). Default: ~/.local/share/frontier-orchestration/ledger.
Set ledger.path (and optionally ledger.log) in the config to keep it inside an Obsidian vault.

    <ledger>/
        README.md                     hub (how the loop works)
        reviewer-priors.md            measured hit rates per model x artefact kind
        lessons/fo-L001-<slug>.md     one lesson, with evidence and counter-evidence
        runs/fo-run-<id>.md           one orchestration run (rounds, verdicts, what converged)
        log.md                        newest-first activity log (or ledger.log)

Status rule (computed, never hand-set). A run counts once, and only for its LATEST verdict on a
lesson: reinforcing with a run that had contradicted the lesson moves that run, and the reverse.
    candidate  - 1 distinct confirming run
    confirmed  - >= 2 distinct confirming runs, and fewer distinct runs contradict it
    disputed   - at least as many distinct runs contradict it as confirm it (re-check before use)
    retired    - set by `retire`; kept for history, never recalled; `--unretire` to revive

Usage: fo.py lessons <command> (stdlib only)
    init
    recall     [--tags a,b] [--kind k] [--all] [--limit N]     (default: no limit)
    add        --slug s --rule "..." --why "..." --kind k --tags a,b --run RUN
               --evidence "..." [--source PATH] [--apply "..."] [--force]
    reinforce  ID --run RUN --evidence "..." [--source PATH] [--unretire]
    contradict ID --run RUN --evidence "..." [--source PATH] [--unretire]
    retire     ID --reason "..." [--run RUN]
    run-new    --id YYYY-MM-DD-project-slug-name --project SLUG --artefact KIND --title "..."
    run-time   RUN --stage STAGE --seconds N [--note "..."]
    run-round  RUN --round N --reviewer ID --verdict VERDICT --cause CAUSE
               [--findings N] [--held N] [--refuted N] [--introduced N --preexisting N]
               [--fix-design yes|no] [--note "..."] [--replace] [--over-cap "..."]
               (the round cap of fo.py policy counts fix rounds: the earlier rounds of the note
               with a request_changes row or a held finding, when the note proves that count,
               else round numbers; pass --held on every approve row; a round above the cap needs
               --over-cap "REASON"; the reason goes into the Note cell after the marker
               "[fo:over-cap]")
    run-close  RUN
    rounds     [--since YYYY-MM-DD] [--json]                (read only)
    lint

Free text (rule, why, apply, evidence, reason, title) is folded to one line, so it can never
create a Markdown heading or a fake frontmatter key. Run ids are lower-case ASCII and must match
an existing run note by exact name. Every write is atomic (temp file + fsync + rename, file mode
kept) under one folder lock, and adds an entry at the top of the log.
"""

import argparse
import datetime as dt
import fcntl
import json
import math
import os
import re
import sys
import tempfile

import fo_args
import fo_policy

ROOT = LESSONS = RUNS = LOG = ""
LOG_INSIDE = True
# The policy in effect, as a function (fo_policy.resolve); run-round and rounds call it first, for
# the round cap. fo.py sets it (configure_policy); None (a direct call of main) means no cap.
POLICY = None
LOG_HEADER = "# frontier-orchestration ledger log\n\nNewest entries first.\n\n"


def configure(root: str, log: str) -> None:
    """Point the ledger at a folder. Called by fo.py before any command."""
    global ROOT, LESSONS, RUNS, LOG, LOG_INSIDE
    ROOT = os.path.abspath(os.path.expanduser(root))
    LESSONS = os.path.join(ROOT, "lessons")
    RUNS = os.path.join(ROOT, "runs")
    LOG = os.path.abspath(os.path.expanduser(log))
    LOG_INSIDE = os.path.dirname(LOG) == ROOT


def configure_policy(get) -> None:
    """get(): the policy in effect (fo_policy.resolve), or None for no round cap. Called by fo.py."""
    global POLICY
    POLICY = get


def round_cap() -> tuple:
    """(the round cap, its profile), or (None, None) when no policy is set."""
    if POLICY is None:
        return None, None
    pol = POLICY()
    return pol["max_rounds"], pol["profile"]
KINDS = ["routing", "reviewer-prior", "review-loop", "fix-design", "verification",
         "estimating", "scheduling", "harness", "release"]
ARTEFACTS = ["estimate-raw", "estimate-verified", "code", "schedule", "content", "other"]
STAGES = ["write", "check", "review", "verify", "fix", "integrate", "wait", "other"]
SECONDS_RE = re.compile(r"[0-9]+(?:\.[0-9])?", re.ASCII)  # the stored form: at most one decimal
TIMING_HEAD = "| Stage | Seconds | Note |\n|---|---|---|\n"
# What a review round found, one closed value. The cause belongs to the round: every row of a
# round (one row per reviewer) has the same cause. Order is the print order.
CAUSES = ("first_review", "fix_regression", "incomplete_fix", "same_class", "original_defect", "old_debt",
          "refuted_only", "reviewer_disagreement", "packet_error", "no_verdict", "final_approve", "other")
CAUSE_HELP = {
    "first_review": "round 1 of the run, even when it approves",
    "fix_regression": "it found a new defect that the last fix made",
    "incomplete_fix": "it found the same defect at the same place: the last fix was not complete",
    "same_class": "it found the same defect class as an earlier round, at another place",
    "original_defect": "it found a real defect in the original work that was missed before",
    "old_debt": "it found a defect that was there before this change",
    "refuted_only": "it found nothing real: every finding was refuted (0 held)",
    "reviewer_disagreement": "an extra round only to settle a disagreement between reviewers",
    "packet_error": "it found that the coordinator sent a wrong or incomplete packet",
    "no_verdict": "this reviewer gave no verdict (failed, timeout, empty); verdict no_verdict only",
    "final_approve": "every reviewer approved and no fix followed: the last round",
    "other": "none of the above",
}
# The causes that a better process could have prevented. One place: run-round, run-close,
# rounds and the docs all use it.
AVOIDABLE = ("fix_regression", "incomplete_fix", "same_class", "packet_error", "no_verdict")
AVOIDABLE_RULE = ("a round is avoidable when its cause is "
                  + ", ".join(AVOIDABLE[:-1]) + " or " + AVOIDABLE[-1])
# How to pick the cause. The help of run-round prints these lines; references/ledger.md says the same.
CAUSE_RULES = (
    "The cause belongs to the round: what the round found. Every row of a round has the same",
    "cause, also the row of a reviewer that approves in a round that is not the last.",
    "When a round found more than one kind of defect, and one kind is not avoidable, use that one.",
    "Round 1 is always first_review, and first_review is only for round 1.",
    "A reviewer that gives no verdict gets a row with verdict no_verdict and cause no_verdict.",
    "Run it again on the same commit with the SAME round number; that row gets the round cause.",
    "Every other new review is a new round.",
    "final_approve: every row of the round approves and no round follows it. When an approve",
    "round finds defects that you then fix, use the cause of those defects.",
    "refuted_only: no row of the round has a held finding.",
)
UNRECORDED = "unrecorded"  # a round row with no cause: a hand row, or a note from before the column
MIXED = "mixed"  # a round whose rows have more than one cause (only from a hand edit; lint reports it)
VERDICTS = ("approve", "request_changes", "no_verdict")
ROUND_COLS = ("Round", "Reviewer", "Verdict", "Cause", "Findings", "Held", "Refuted",
              "Introduced / pre-existing", "Fix design given", "Date", "Note")
ROUNDS_HEAD = "| " + " | ".join(ROUND_COLS) + " |\n" + "|---" * len(ROUND_COLS) + "|\n"
MAX_ROUND = 9999
ID_RE = re.compile(r"^FO-L(\d{3,})$")
RUN_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9]+(?:-[a-z0-9]+)*", re.ASCII)
LIST_KEYS = ("tags", "runs", "contradicted_by")


class NoteError(Exception):
    pass


class InputRefused(SystemExit):
    """Bad input on the command line (rule "bad input sends nothing"): a typed value or a ledger
    reference that does not resolve. It keeps the message and exit code 1 of a plain SystemExit.
    A ledger that cannot be used stays a plain SystemExit, and fo.py counts it as ok=false."""


def today() -> str:
    return dt.date.today().isoformat()


def one_line(s: str) -> str:
    """Fold any text to one line: no newline, no U+2028/2029/0085, no tab runs.

    A line that would start with '#' is escaped, so it can never become a Markdown heading."""
    out = " ".join((s or "").split())
    return "\\" + out if out.startswith("#") else out


# ---------- frontmatter codec (inline lists written; inline AND block lists read) ----------

def dump_value(v):
    # ensure_ascii keeps U+2028/2029/0085 escaped, so a value is always exactly one line
    if isinstance(v, list):
        return "[" + ", ".join(json.dumps(x, ensure_ascii=True) for x in v) + "]"
    if isinstance(v, int):
        return str(v)
    return json.dumps(v, ensure_ascii=True)


def load_scalar(raw: str):
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            inner = raw[1:-1].strip()
            return [x.strip().strip('"').strip("'") for x in inner.split(",")] if inner else []
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    if raw.startswith('"'):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw.strip('"')
    return raw.strip("'")


def read_note(path: str):
    with open(path, encoding="utf-8-sig") as f:
        return parse_note(f.read(), path)


def parse_note(text: str, path: str):
    """(frontmatter, body) of a note text. NoteError when the frontmatter cannot be read."""
    m = re.match(r"^---\n(.*?)\n---(?:\n|\Z)(.*)$", text, re.S)
    if not m:
        raise NoteError(f"{path}: no frontmatter block")
    meta, key = {}, None
    for line in m.group(1).split("\n"):
        if not line.strip():
            continue
        item = re.match(r"^\s*-\s+(.*)$", line)
        if item and key is not None and isinstance(meta.get(key), list):
            meta[key].append(load_scalar(item.group(1)))
            continue
        kv = re.match(r"^([A-Za-z_][\w-]*):(.*)$", line)
        if not kv:
            raise NoteError(f"{path}: frontmatter line not understood: {line[:60]!r}")
        key, raw = kv.group(1), kv.group(2)
        meta[key] = [] if raw.strip() == "" else load_scalar(raw)
    for k in LIST_KEYS:
        if k in meta and isinstance(meta[k], str):
            meta[k] = [meta[k]] if meta[k] else []
    return meta, m.group(2)


def render(meta: dict, body: str) -> str:
    head = "\n".join(f"{k}: {dump_value(v)}" for k, v in meta.items())
    return f"---\n{head}\n---\n{body}"


def atomic_write(path: str, text: str) -> None:
    path = os.path.realpath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = os.stat(path).st_mode & 0o7777 if os.path.exists(path) else 0o644
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".fo-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def require_vault():
    """Make the ledger folder on first use and check that every part of it can be written.

    An explicit log OUTSIDE the ledger must already exist. Raises SystemExit with the reason."""
    if not ROOT:
        raise SystemExit("ledger not configured (internal error: call configure first)")
    for d in (ROOT, LESSONS, RUNS):
        os.makedirs(d, exist_ok=True)
    folders = [ROOT, LESSONS, RUNS]
    log_on = not os.environ.get("FO_NO_LOG")
    if log_on:
        if os.path.lexists(LOG) and not os.path.isfile(LOG):
            raise SystemExit(f"{LOG} is not a regular file; the ledger log must be a file")
        if not os.path.exists(LOG) and not LOG_INSIDE:
            raise SystemExit(f"missing {LOG}; refusing to start a new log in the wrong place "
                             "(create it, or unset ledger.log)")
        if os.path.exists(LOG) and not os.access(LOG, os.R_OK | os.W_OK):
            raise SystemExit(f"{LOG} cannot be read and written by you")
        folders.append(os.path.dirname(os.path.realpath(LOG)))  # its lock file and new versions go here
    for d in folders:
        try:  # a new file only, never an old one
            fd, probe = tempfile.mkstemp(dir=d, prefix=".fo-write-test-")
            os.close(fd)
            os.remove(probe)
        except OSError as e:
            raise SystemExit(f"{d} is not writable: {e.strerror or type(e).__name__}")
    if log_on:
        try:  # every log write takes this lock: it must open now, not after a run note is written
            open(_log_lock_path(), "a").close()
        except OSError as e:
            raise SystemExit(f"{_log_lock_path()} cannot be opened: {e.strerror or type(e).__name__}")
    if log_on and not os.path.exists(LOG):  # inside the ledger (checked above): start it here
        _create_log()


def _log_lock_path() -> str:
    """The log can be shared by several ledgers (ledger.log): its lock sits beside the real file."""
    real = os.path.realpath(LOG)  # one lock per real file, even through a symlink
    return os.path.join(os.path.dirname(real), "." + os.path.basename(real) + ".fo-lock")


def _create_log() -> None:
    """Start the log, but never over one that another process made in the meantime.

    Runs under the same lock as log_entry(), so no writer sees a half-made log. O_EXCL (not a
    hard link or rename) works on every file system, and an existing log is never replaced."""
    with open(_log_lock_path(), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            fd = os.open(LOG, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            return
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(LOG_HEADER)
            f.flush()
            os.fsync(f.fileno())


class FolderLock:
    """The ledger lock. vault=False leaves require_vault() to the caller, still under the lock:
    run-round makes its round cap decision first, so a ledger that cannot be used never turns a
    cap refusal (no event) into an ok=false event."""

    def __init__(self, vault: bool = True):
        self.vault = vault

    def __enter__(self):
        if not ROOT:
            raise SystemExit("ledger not configured (internal error: call configure first)")
        os.makedirs(ROOT, exist_ok=True)
        self.f = open(os.path.join(ROOT, ".fo-lock"), "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        try:
            if self.vault:
                require_vault()  # first-use set-up runs under the lock: two writers cannot race it
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def log_entry(title: str, lines: list) -> None:
    if os.environ.get("FO_NO_LOG"):  # bulk imports write one summary entry themselves
        return
    entry = f"## [{today()}] learn | {one_line(title)}\n" + "".join(f"- {one_line(l)}\n" for l in lines) + "\n"
    # The log can be shared by several ledgers (ledger.log): lock the log itself, not only the folder.
    with open(_log_lock_path(), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with open(LOG, encoding="utf-8") as f:
            old = f.read()
        if old.startswith(LOG_HEADER):
            atomic_write(LOG, LOG_HEADER + entry + old[len(LOG_HEADER):])
        else:
            atomic_write(LOG, entry + old)


# ---------- lessons ----------

def lesson_files():
    if not os.path.isdir(LESSONS):
        return []
    return sorted(os.path.join(LESSONS, f) for f in os.listdir(LESSONS)
                  if f.startswith("fo-L") and f.endswith(".md"))


def all_lessons(errors=None):
    out = []
    for p in lesson_files():
        try:
            meta, body = read_note(p)
        except NoteError as e:
            if errors is None:
                print(f"warning: skipped {e}", file=sys.stderr)
            else:
                errors.append(str(e))
            continue
        meta["id"] = str(meta.get("id", ""))
        out.append((p, meta, body))
    return out


def find(lesson_id: str):
    lesson_id = lesson_id.upper()
    hits = [(p, m, b) for p, m, b in all_lessons() if m["id"] == lesson_id]
    if not hits:
        raise InputRefused(f"unknown lesson {lesson_id}")
    if len(hits) > 1:
        raise SystemExit(f"{lesson_id} is in {len(hits)} files (sync conflict copy?): "
                         + ", ".join(os.path.basename(h[0]) for h in hits) + ". Fix that first.")
    return hits[0]


def confirming(meta):
    return set(meta.get("runs", [])) - set(meta.get("contradicted_by", []))


def status_of(meta: dict) -> str:
    if meta.get("status") == "retired":
        return "retired"
    runs = len(confirming(meta))
    contra = len(set(meta.get("contradicted_by", [])))
    if contra and contra >= runs:
        return "disputed"
    return "confirmed" if runs >= 2 else "candidate"


def run_link(run: str) -> str:
    return f"[[fo-run-{run}]]"


def evidence_line(run: str, text: str, source) -> str:
    src = f" (source: `{one_line(source)}`)" if source else ""
    return f"- {today()} {run_link(run)} — {one_line(text)}{src}\n"


def insert_under(body: str, heading: str, line: str) -> str:
    m = re.search(rf"(?m)^## {re.escape(heading)}[ \t]*\n", body)
    if not m:
        return body.rstrip("\n") + f"\n\n## {heading}\n{line}"
    head, tail = body[:m.end()], body[m.end():]
    nxt = re.search(r"(?m)^## ", tail)
    section = tail[:nxt.start()] if nxt else tail
    rest = tail[nxt.start():] if nxt else ""
    kept = section.rstrip("\n")
    return head + (kept + "\n" if kept else "") + line + ("\n" + rest if rest else "")


def ensure_run(run: str) -> None:
    if not RUN_RE.fullmatch(run):
        raise InputRefused(f"bad run id {run!r}: use lower-case YYYY-MM-DD-project-slug-name")
    name = f"fo-run-{run}.md"
    try:
        names = os.listdir(RUNS) if os.path.isdir(RUNS) else []
    except OSError as e:  # never a crash: the same refusal (no event) for every subcommand
        raise InputRefused(f"the runs folder cannot be listed ({e.strerror or type(e).__name__}), so run note "
                           f"{name} cannot be found") from None
    if name not in names:
        raise InputRefused(f"run note {name} does not exist (exact name); create it first with run-new")


def make_slug(s: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", s.lower()).strip("-")[:60]
    return slug or "lesson"


def cmd_add(a):
    if a.kind not in KINDS:
        raise InputRefused(f"--kind must be one of {KINDS}")
    rule = one_line(a.rule)
    if not rule:
        raise InputRefused("--rule is empty")
    slug = make_slug(a.slug) if make_slug(a.slug) != "lesson" else make_slug(rule)
    with FolderLock():
        ensure_run(a.run)
        dup = similar(rule)
        if dup and not a.force:
            raise InputRefused(f"rule looks like {dup[0]} ({dup[1]:.2f} overlap): reinforce it, or pass --force")
        nums = [int(ID_RE.match(m["id"]).group(1)) for _, m, _ in all_lessons() if ID_RE.match(m["id"])]
        lid = f"FO-L{(max(nums) + 1 if nums else 1):03d}"
        tags = [t.strip() for t in a.tags.split(",") if t.strip()]
        meta = {"type": "lesson", "id": lid, "title": rule, "status": "candidate", "kind": a.kind,
                "tags": ["frontier-orchestration", "lesson", *tags], "rule": rule, "runs": [a.run],
                "contradicted_by": [], "created": today(), "updated": today()}
        body = (f"\n# {lid} — {rule}\n\n## Rule\n{rule}\n\n## Why\n{one_line(a.why)}\n\n"
                f"## How to apply\n{one_line(a.apply) or 'State the concrete trigger and action when this lesson is reinforced.'}\n\n"
                f"## Evidence\n{evidence_line(a.run, a.evidence, a.source)}\n## Counter-evidence\n")
        path = os.path.join(LESSONS, f"fo-{lid[3:]}-{slug}.md")
        atomic_write(path, render(meta, body))
        link_run(a.run, lid, "new")
        log_entry(f"frontier-orchestration lesson {lid} added (candidate)",
                  [f"Rule: {rule}", f"Run: {run_link(a.run)}", f"Location: {os.path.relpath(path, ROOT)}"])
    print(lid, path)


def bump(a, contra: bool):
    with FolderLock():
        ensure_run(a.run)
        p, meta, body = find(a.id)
        if meta.get("status") == "retired":
            if not a.unretire:
                raise InputRefused(f"{meta['id']} is retired; pass --unretire to revive it with this evidence")
            meta["status"] = "candidate"
        before = status_of(meta)
        runs, contra_runs = list(meta.get("runs", [])), list(meta.get("contradicted_by", []))
        note = ""
        if contra:
            if a.run in runs:
                runs.remove(a.run)
                note = " (this run had confirmed it; its verdict is now: contradicts)"
            if a.run not in contra_runs:
                contra_runs.append(a.run)
            body = insert_under(body, "Counter-evidence", evidence_line(a.run, a.evidence + note, a.source))
        else:
            if a.run in contra_runs:
                contra_runs.remove(a.run)
                note = " (this run had contradicted it; its verdict is now: confirms)"
            if a.run not in runs:
                runs.append(a.run)
            body = insert_under(body, "Evidence", evidence_line(a.run, a.evidence + note, a.source))
        meta["runs"], meta["contradicted_by"] = runs, contra_runs
        meta["status"] = status_of(meta)
        meta["updated"] = today()
        atomic_write(p, render(meta, body))
        verb = "contradicted" if contra else "reinforced"
        link_run(a.run, meta["id"], verb)
        after = meta["status"]
        log_entry(f"frontier-orchestration lesson {meta['id']} {verb} ({before} → {after})",
                  [f"Rule: {meta.get('rule')}", f"Run: {run_link(a.run)}", f"Evidence: {a.evidence}"])
    print(meta["id"], before, "->", after)


def cmd_retire(a):
    with FolderLock():
        if a.run:
            ensure_run(a.run)
        p, meta, body = find(a.id)
        meta["status"] = "retired"
        meta["updated"] = today()
        body = insert_under(body, "Counter-evidence", f"- {today()} RETIRED — {one_line(a.reason)}"
                            + (f" ({run_link(a.run)})" if a.run else "") + "\n")
        atomic_write(p, render(meta, body))
        log_entry(f"frontier-orchestration lesson {meta['id']} retired", [f"Reason: {a.reason}"])
    print(meta["id"], "retired")


def cmd_recall(a, stats=None):
    want = {t.strip() for t in (a.tags or "").split(",") if t.strip()}
    rows, seen = [], {}
    for p, meta, _ in all_lessons():
        if meta["id"] in seen:
            print(f"warning: {meta['id']} in two files ({os.path.basename(seen[meta['id']])}, {os.path.basename(p)})",
                  file=sys.stderr)
        seen[meta["id"]] = p
        st = status_of(meta)
        if st == "retired":
            continue
        if st == "candidate" and not (a.all or want):
            continue
        tags = set(meta.get("tags", []))
        if want and not (want & tags) and meta.get("kind") not in want:
            continue
        if a.kind and meta.get("kind") != a.kind:
            continue
        rank = {"confirmed": 0, "disputed": 1, "candidate": 2}[st]
        rows.append((rank, -len(confirming(meta)), meta["id"], st, p, meta))
    rows.sort(key=lambda r: r[:5])
    shown = rows if not a.limit else rows[: a.limit]
    if stats is not None:
        stats["n_recalled"] = len(shown)
    for _, negn, lid, st, _, meta in shown:
        flag = " ⚠ re-check" if st == "disputed" else ""
        print(f"{lid} [{st} ×{-negn}] ({meta.get('kind')}) {one_line(str(meta.get('rule')))}{flag}")
    if len(shown) < len(rows):
        print(f"({len(rows) - len(shown)} more; use --limit 0 for all)")
    if not rows:
        print("(no lessons match; run with --all, or widen --tags)")
    pri = os.path.join(ROOT, "reviewer-priors.md")
    if os.path.exists(pri):
        print(f"\nReviewer priors: {pri}")


# ---------- runs ----------

def link_run(run: str, lid: str, verb: str) -> None:
    p = os.path.join(RUNS, f"fo-run-{run}.md")
    meta, body = read_note(p)
    body = insert_under(body, "Lessons", f"- [[{lesson_file_stem(lid)}]] {verb}\n")
    meta["updated"] = today()
    atomic_write(p, render(meta, body))


def lesson_file_stem(lid: str) -> str:
    for p, meta, _ in all_lessons():
        if meta["id"] == lid:
            return os.path.basename(p)[:-3]
    return lid


def cmd_run_new(a):
    if not RUN_RE.fullmatch(a.id):
        raise InputRefused("--id must look like YYYY-MM-DD-project-slug-name (lower-case ASCII)")
    if a.artefact not in ARTEFACTS:
        raise InputRefused(f"--artefact must be one of {ARTEFACTS}")
    p = os.path.join(RUNS, f"fo-run-{a.id}.md")
    with FolderLock():
        if os.path.exists(p):
            raise InputRefused(f"exists: {p}")
        title, project = one_line(a.title), make_slug(a.project)
        meta = {"type": "run", "id": a.id, "title": title, "project": project, "artefact": a.artefact,
                "status": "open", "tags": ["frontier-orchestration", "run", project],
                "created": today(), "updated": today()}
        body = (f"\n# {title}\n\nProject: [[{project}]] · artefact: {a.artefact}\n\n"
                "## Routing\n| Role | Model (exact id reached) | Why |\n|---|---|---|\n\n"
                "## Rounds\n" + ROUNDS_HEAD + "\n"
                "## Timing\n" + TIMING_HEAD + "\n"
                "## What converged it\n\n## What wasted rounds\n\n## What slipped past every reviewer\n\n"
                "## Priors that were wrong\n\n## Lessons\n")
        atomic_write(p, render(meta, body))
        log_entry(f"frontier-orchestration run {a.id} opened", [f"Title: {title}", f"Location: {os.path.relpath(p, ROOT)}"])
    print(p)


def cmd_run_close(a, stats=None):
    with FolderLock():
        ensure_run(a.id)
        p = os.path.join(RUNS, f"fo-run-{a.id}.md")
        meta, body = read_note(p)
        meta["status"], meta["updated"] = "closed", today()
        atomic_write(p, render(meta, body))
        log_entry(f"frontier-orchestration run {a.id} closed", [f"Run: {run_link(a.id)}"])
    if stats is not None:
        stats["timing"] = timing_totals(body)  # no round field: schema 5 has none (see NOT_IN_SCHEMA)
    print(a.id, "closed")
    for line in timing_summary(body):
        print(line)
    for line in rounds_lines(round_summary([body])):
        print(line)


# ---------- timing ----------

def parse_seconds(raw: str):
    """A finite number >= 0 as the stored text (at most one decimal), or None.

    Plain digits only: a sign, an exponent, nan, inf and every other text are refused."""
    raw = (raw or "").strip()
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw, re.ASCII):
        return None
    v = round(float(raw), 1)
    if not math.isfinite(v):
        return None
    return fmt_seconds(v)


def fmt_seconds(v: float) -> str:
    v = round(v, 1)
    return str(int(v)) if v == int(v) else f"{v:.1f}"


def section_span(body: str, heading: str):
    """(start of the heading line, end of the section) or None. The section ends at the next '## '."""
    m = re.search(rf"(?m)^## {re.escape(heading)}[ \t]*$", body)
    if not m:
        return None
    nxt = re.search(r"(?m)^## ", body[m.end():])
    return m.start(), (m.end() + nxt.start() if nxt else len(body))


def add_timing_section(body: str) -> str:
    """Give an old run note its Timing table: after the Rounds section, else at the end."""
    block = "## Timing\n" + TIMING_HEAD
    rounds = section_span(body, "Rounds")
    if rounds and rounds[1] < len(body):  # another section follows Rounds: go between them
        return body[:rounds[1]] + block + "\n" + body[rounds[1]:]
    return body.rstrip("\n") + "\n\n" + block


def append_timing_row(body: str, row: str) -> str:
    """Put the row after the last table line of the Timing section, so text below the table
    (a note by hand) never splits it."""
    if not section_span(body, "Timing"):
        body = add_timing_section(body)
    start, end = section_span(body, "Timing")
    lines = body[start:end].split("\n")
    table = [i for i, line in enumerate(lines) if line.startswith("|")]
    if table:
        lines.insert(table[-1] + 1, row)
    else:  # the heading is there but its table is gone: start the table again
        lines[1:1] = TIMING_HEAD.rstrip("\n").split("\n") + [row]
    return body[:start] + "\n".join(lines) + body[end:]


def timing_rows(body: str):
    """[(line number in the section, cells)] of every data row of the Timing table."""
    span = section_span(body, "Timing")
    if not span:
        return []
    out = []
    for n, line in enumerate(body[span[0]:span[1]].split("\n")):
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells == ["Stage", "Seconds", "Note"] or all(re.fullmatch(r":?-+:?", c) for c in cells):
            continue
        out.append((n, cells))
    return out


def timing_problem(cells: list):
    """Why a row is malformed, or None. Never quotes the row: its text came from a person."""
    if len(cells) != 3:
        return f"has {len(cells)} cells, not 3"
    if cells[0] not in STAGES:
        return f"stage is not one of {STAGES}"
    if not SECONDS_RE.fullmatch(cells[1]):
        return "seconds is not a number >= 0 with at most one decimal"
    return None


def timing_totals(body: str) -> tuple:
    """(seconds per stage of the valid rows, number of malformed rows)."""
    per, bad = {}, 0
    for _, cells in timing_rows(body):
        if timing_problem(cells):
            bad += 1
            continue
        per[cells[0]] = per.get(cells[0], 0.0) + float(cells[1])
    return per, bad


def timing_summary(body: str) -> list:
    """Total, seconds per stage (high to low) and the slowest stage. [] when there are no rows."""
    per, bad = timing_totals(body)
    if not per and not bad:
        return []
    total = sum(per.values())
    order = sorted(per, key=lambda s: (-per[s], STAGES.index(s)))  # ties: the stage order
    out = [f"timing: {fmt_seconds(total)} s recorded"]
    out += [f"  {s:<10} {fmt_seconds(per[s])} s" for s in order]
    if bad:
        out.append(f"  ({bad} malformed timing row(s) not counted; run lint)")
    if total > 0:
        top = order[0]
        out.append(f"slowest stage: {top} ({fmt_seconds(per[top])} s, "
                   f"{round(100 * per[top] / total)}% of the recorded time)")
    elif per:
        out.append("slowest stage: none (every recorded time is 0 s)")
    return out


def cmd_run_time(a, stats=None):
    if a.stage not in STAGES:
        raise InputRefused(f"--stage must be one of {STAGES}")
    secs = parse_seconds(a.seconds)
    if secs is None:
        raise InputRefused("--seconds must be a number >= 0, for example 90 or 12.5")
    note = one_line(a.note).replace("|", "/")  # a pipe would add a cell and break the table
    with FolderLock():
        ensure_run(a.id)
        p = os.path.join(RUNS, f"fo-run-{a.id}.md")
        meta, body = read_note(p)
        body = append_timing_row(body, f"| {a.stage} | {secs} | {note} |")
        meta["updated"] = today()
        atomic_write(p, render(meta, body))
        log_entry(f"frontier-orchestration run {a.id} timing",
                  [f"Run: {run_link(a.id)}", f"Stage: {a.stage}", f"Seconds: {secs}"])
    if stats is not None:
        stats["stage"] = a.stage  # only after the row and the log entry are written
    print(a.id, a.stage, secs, "s")


# ---------- rounds ----------
# One row per reviewer per round in the Rounds table. Several reviewers in one round are several
# rows with the same round number. The Cause column makes the table countable; rows without a
# cause (hand rows, old notes) count as "unrecorded".

def parse_whole(raw: str, low: int, high: int):
    """A whole number in [low, high] written as plain digits, or None. No sign, no decimal."""
    raw = (raw or "").strip()
    if not re.fullmatch(r"[0-9]{1,7}", raw, re.ASCII):
        return None
    v = int(raw)
    return v if low <= v <= high else None


def parse_round(raw: str):
    return parse_whole(raw, 1, MAX_ROUND)


def split_cells(line: str) -> list:
    """The cells of one table line. A pipe written as \\| stays inside its cell."""
    t = line.strip()
    if t.startswith("|"):
        t = t[1:]
    if t.endswith("|") and not t.endswith("\\|"):
        t = t[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", t)]


def is_separator(cells: list) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-+:?", c) for c in cells)


def rounds_block(body: str):
    """(section span, section lines, first table line, end of the table) of the Rounds section.

    Line 0 is the heading. The table is the first run of lines that start with '|'. The table
    values are None when the section has no table. None when there is no Rounds section."""
    span = section_span(body, "Rounds")
    if not span:
        return None
    lines = body[span[0]:span[1]].split("\n")
    first = next((i for i, line in enumerate(lines) if line.startswith("|")), None)
    if first is None:
        return span, lines, None, None
    end = first + 1
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    return span, lines, first, end


def round_rows(body: str) -> tuple:
    """(header cells or None, [(line number in the section, cells)]) of the Rounds table."""
    found = rounds_block(body)
    if not found or found[2] is None:
        return None, []
    _, lines, first, end = found
    rows = []
    for n in range(first + 1, end):
        cells = split_cells(lines[n])
        if not is_separator(cells):
            rows.append((n, cells))
    return split_cells(lines[first]), rows


def valid_day(raw: str):
    """The day as YYYY-MM-DD when raw is a real date in that form, else None."""
    if not DATE_RE.fullmatch(raw or ""):
        return None
    try:
        return dt.date.fromisoformat(raw).isoformat()
    except ValueError:
        return None


def norm_verdict(raw: str) -> str:
    """A verdict cell in the closed form where possible: 'No verdict' and 'NO_VERDICT' read as no_verdict."""
    return "_".join(raw.lower().split())


def rule_problem(n, verdict: str, cause: str, held, dash: str = ""):
    """Why one row breaks a cause rule, or None. dash="--" words it for the command line.

    One place for the row rules: run-round refuses with it before it writes, and lint reports it."""
    if verdict == "no_verdict" and cause != "no_verdict":
        return f"{dash}verdict no_verdict needs {dash}cause no_verdict"
    if cause == "no_verdict" and verdict != "no_verdict":
        return f"{dash}cause no_verdict needs {dash}verdict no_verdict"
    if cause == "final_approve" and verdict != "approve":
        return f"{dash}cause final_approve needs {dash}verdict approve"
    if cause == "first_review" and n != 1:
        return f"{dash}cause first_review is only for {dash}round 1"
    if n == 1 and cause not in ("first_review", "no_verdict"):
        return f"{dash}round 1 needs {dash}cause first_review (or no_verdict, with {dash}verdict no_verdict)"
    if cause == "refuted_only" and held:
        return f"{dash}cause refuted_only needs {dash}held 0"
    return None


def parse_rows(body: str) -> tuple:
    """(header cells or None, [row]) of the Rounds table. Each row is a dict:
    n (line in the section), cells, round (int or None), key (the round key for grouping),
    reviewer, verdict, cause ("" = unrecorded), date (a valid day or None), counts, and
    bad (why the row cannot be counted, or None) and why (a rule it breaks, or None).
    A reason never quotes the row: its text came from a person.

    This is the tolerant reader of lint, rounds and run-close: old and hand-made notes stay
    readable. The round cap does not trust it: it reads only a proven table (cap_round)."""
    header, rows = round_rows(body)
    out = []
    for n, cells in rows:
        def get(name, default_index=None):
            i = header.index(name) if name in header else default_index
            return cells[i] if i is not None and i < len(cells) else ""
        raw = get("Round", 0)
        r = {"n": n, "cells": cells, "round": parse_round(raw), "reviewer": get("Reviewer", 1),
             "verdict": get("Verdict", 2), "cause": get("Cause"), "held_cell": get("Held"), "date": None,
             "bad": None, "why": None}
        for k in ("Findings", "Held", "Refuted"):
            r[k.lower()] = parse_whole(get(k), 0, 999999)
        r["key"] = r["round"] if r["round"] is not None else (raw.lower() if raw else ("row", n))
        if r["cause"]:
            day = get("Date")
            if r["cause"] not in CAUSES:
                r["bad"] = f"cause is not one of {list(CAUSES)}"
            elif r["round"] is None:
                r["bad"] = "round is not a whole number of 1 or more"
            elif r["verdict"] not in VERDICTS:
                r["bad"] = f"verdict is not one of {list(VERDICTS)}"
            elif day and not valid_day(day):
                r["why"] = "date is not a day YYYY-MM-DD"
            else:
                r["why"] = rule_problem(r["round"], r["verdict"], r["cause"], r["held"])
            r["date"] = valid_day(day)
        out.append(r)
    return header, out


def same_reviewer(a: dict, b: dict) -> bool:
    return a["key"] == b["key"] and a["reviewer"].casefold() == b["reviewer"].casefold()


def duplicates(rows: list) -> list:
    """The rows that repeat an earlier row of the same round and reviewer. Only pairs with a
    recorded row count (old hand notes stay valid). A row after a no_verdict row of the same
    reviewer is the rerun, not a repeat."""
    dup = []
    for i, r in enumerate(rows):
        earlier = [e for e in rows[:i] if same_reviewer(e, r)]
        if earlier and (r["cause"] or any(e["cause"] for e in earlier)) \
                and norm_verdict(earlier[-1]["verdict"]) != "no_verdict":
            dup.append(r)
    return dup


def round_cause(rows: list) -> str:
    """The cause of one round: the cause of its rows with a verdict, else no_verdict when it has
    only no_verdict rows, else unrecorded. MIXED when the rows have more than one cause."""
    causes = {r["cause"] for r in rows if r["cause"] and r["cause"] != "no_verdict"}
    if len(causes) > 1:
        return MIXED
    if causes:
        return causes.pop()
    return "no_verdict" if any(r["cause"] == "no_verdict" for r in rows) else UNRECORDED


def table_problems(rows: list) -> list:
    """[(line numbers, why)] for the recorded rows of one table. Hand rows only count in a repeat."""
    out = []
    for r in rows:
        why = r["bad"] or r["why"]
        if why:
            out.append(([r["n"]], why))
    good = [r for r in rows if not r["bad"]]
    for r in duplicates(good):
        lines = [e["n"] for e in good if same_reviewer(e, r)]
        out.append((lines, f"round {r['key']} has more than one row for one reviewer;"
                    " keep one, or use run-round --replace"))
    by_round = {}
    for r in good:
        if r["round"] is not None:
            by_round.setdefault(r["round"], []).append(r)
    for n, rs in sorted(by_round.items()):
        causes = sorted({r["cause"] for r in rs if r["cause"] and r["cause"] != "no_verdict"})
        if len(causes) > 1:
            out.append(([r["n"] for r in rs if r["cause"]],
                        f"round {n} has more than one cause ({', '.join(causes)}); every row of a round has one cause"))
    finals = [n for n, rs in by_round.items() if any(r["cause"] == "final_approve" for r in rs)]
    if finals:
        first = min(finals)
        later = sorted(n for n in by_round if n > first)
        if later:
            out.append(([], f"round {first} has cause final_approve, so no round can follow it"
                        f" (round {later[0]} does)"))
    return out


def counted_rounds(body: str, since=None, fallback_day=None) -> tuple:
    """({round key: [counted rows]}, number of malformed rows) of one run note.

    A hand row next to a recorded row of the same round and reviewer is not counted, and of two
    recorded rows of one reviewer only the last counts (a no_verdict row before a rerun counts too).
    With since, a round counts when its newest row Date (else fallback_day, the run id date) is
    that day or later."""
    _, rows = parse_rows(body)
    malformed = sum(1 for r in rows if r["bad"])
    good = [r for r in rows if not r["bad"]]
    keep = []
    for i, r in enumerate(good):
        pair = [e for e in good if same_reviewer(e, r)]
        if any(e["cause"] for e in pair):
            if not r["cause"]:
                continue  # a hand row that a recorded row of the same reviewer replaces
            later = [e for e in good[i + 1:] if same_reviewer(e, r) and e["cause"] and e["cause"] != "no_verdict"]
            if r["cause"] != "no_verdict" and later:
                continue  # a repeat: only the last row counts
        keep.append(r)
    rounds = {}
    for r in keep:
        rounds.setdefault(r["key"], []).append(r)
    if since is not None:
        def day(rs):
            days = [r["date"] for r in rs if r["date"]]
            return max(days) if days else fallback_day
        rounds = {k: rs for k, rs in rounds.items() if day(rs) is not None and day(rs) >= since}
    return rounds, malformed


ROUNDS_HEADING_RE = re.compile(r"(?m)^## Rounds[ \t]*$")
FENCE_RE = re.compile(r"(?m)^[ \t]*(?:`{3,}|~{3,})")
DIGITS_RE = re.compile(r"[0-9]+", re.ASCII)


def zero_cell(cell: str) -> bool:
    """True when a Held cell is plain digits that are all 0, of any length (no int() of the text)."""
    return bool(DIGITS_RE.fullmatch(cell)) and not cell.strip("0")


def proven_table(body: str) -> tuple:
    """({round: [(verdict, fix)]}, None) when the Rounds section of the note can prove a count, else
    (None, why). fix is None for an empty Held cell, else True when Held is above 0. Used only by
    the round cap (cap_rounds); lint, rounds and run-close read the note with the tolerant
    parse_rows. why is a few generic words, never note text.

    The section can prove a count only when all of these hold. There is exactly one `## Rounds`
    heading, and no code fence (three or more backticks or tildes at the start of a line) and no
    `<!--` comes before the end of the section: a table inside a fence or a comment is not a table.
    The first line of the section that is not blank is the header that run-round writes
    (ROUND_COLS: every column, exact names, exact order), and the next line is a separator with
    the same cell count. Every line after it, up to the last line that is not blank, is a table row
    (it starts with '|') with exactly that cell count, where Round is plain digits of 1 or more,
    Verdict is one of VERDICTS and Held is empty or plain digits."""
    if len(ROUNDS_HEADING_RE.findall(body)) != 1:
        return None, "the note has no single Rounds heading"
    span = section_span(body, "Rounds")
    if "<!--" in body[:span[1]] or FENCE_RE.search(body[:span[1]]):
        return None, "a code fence or an HTML comment comes before the end of the Rounds section"
    lines = body[span[0]:span[1]].split("\n")[1:]
    while lines and not lines[-1].strip():
        lines.pop()
    while lines and not lines[0].strip():
        lines.pop(0)
    width = len(ROUND_COLS)
    if len(lines) < 2 or not lines[0].startswith("|") or split_cells(lines[0]) != list(ROUND_COLS) \
            or not lines[1].startswith("|") or len(split_cells(lines[1])) != width \
            or not is_separator(split_cells(lines[1])):
        return None, "its table header is not the header that run-round writes"
    at = {c: ROUND_COLS.index(c) for c in ("Round", "Verdict", "Held")}
    rounds = {}
    for line in lines[2:]:
        cells = split_cells(line)
        if not line.startswith("|") or len(cells) != width:
            return None, "a line of the Rounds section is not a full table row"
        k, verdict, held = parse_round(cells[at["Round"]]), cells[at["Verdict"]], cells[at["Held"]]
        if k is None or verdict not in VERDICTS or (held and not DIGITS_RE.fullmatch(held)):
            return None, "a round row has a Round, Verdict or Held cell that cannot be read"
        rounds.setdefault(k, []).append((verdict, not zero_cell(held) if held else None))
    return rounds, None


def cap_rounds(body: str, top: int) -> list:
    """[(K, why)] of the rounds 1 to top, in order: the round number that the round cap checks for
    each round n. K = F + 1 when the note proves F, the fix rounds before round n, else K = n with
    why. One parse of the note for all of them.

    The note proves F only when the table can prove a count (proven_table), every round 1 to n-1
    has a row with the verdict approve or request_changes, and every approve row of those rounds
    has a Held number (an empty Held is "count not given", not 0). F is the number of rounds below
    n with a request_changes row or a Held value above 0. So K is never above n: the cap is never
    stricter than the round number alone. Known limit: a missing row of a second reviewer cannot be
    seen."""
    rounds, why = proven_table(body)
    out, fixes = [], 0
    for n in range(1, top + 1):
        if why is None and n > 1:
            rows = rounds.get(n - 1, [])
            if not any(v in ("approve", "request_changes") for v, _ in rows):
                why = f"round {n - 1} has no row with the verdict approve or request_changes"
            elif any(v == "approve" and fix is None for v, fix in rows):
                why = f"an approve row of round {n - 1} has no Held number"
            else:
                fixes += any(v == "request_changes" or fix for v, fix in rows)
        out.append((n, why) if why else (fixes + 1, None))
    return out


def cap_round(body: str, n: int) -> tuple:
    """(K, why) of round n (cap_rounds)."""
    return cap_rounds(body, n)[-1]


UNREADABLE = (OSError, ValueError, NoteError)  # a note that cannot be read for the cap proves nothing


def cap_round_of(run: str, n: int) -> tuple:
    """Read only, no lock: cap_round of the run note. A note that does not exist is refused
    (ensure_run); a note that cannot be read proves nothing: (n, why)."""
    ensure_run(run)
    try:
        _, body = read_note(os.path.join(RUNS, f"fo-run-{run}.md"))
    except UNREADABLE:
        return n, "the run note cannot be read"
    return cap_round(body, n)


def maybe_fix_round(body: str, n: int) -> bool:
    """For the downgrade check of run-round --replace: True when round n of the note is a fix round
    or could be one. Only a row with the verdict approve and Held 0, or no_verdict with Held empty
    or 0, is surely not a fix row (Held 0 is plain digits that are all 0: zero_cell); any other row
    (request_changes, an empty Held on approve, a cell that cannot be read) counts. A row that
    cannot be read also stops the proof, so the safe side is the same before and after the write."""
    def surely_not(r):
        held = r["held_cell"]
        if r["verdict"] == "approve":
            return zero_cell(held)
        return r["verdict"] == "no_verdict" and (held == "" or zero_cell(held))
    return any(r["round"] == n and not surely_not(r) for r in parse_rows(body)[1])


def later_round(body: str, n: int) -> bool:
    """For the downgrade check: True when the note may have a round above n. Read tolerantly, on the
    safe side: every line from the first Rounds heading to the end of the note that starts with
    '|' (after spaces or '>' quote marks) and whose first cell is plain digits above n counts, also
    after a blank line, other text or another heading. The digits are compared as text (no int())."""
    m = ROUNDS_HEADING_RE.search(body)
    if not m:
        return True
    top = str(n)
    for line in body[m.start():].split("\n"):
        t = line.lstrip(" \t>")
        if t.startswith("|"):
            key = split_cells(t)[0].lstrip("0")
            if DIGITS_RE.fullmatch(split_cells(t)[0]) and (len(key), key) > (len(top), top):
                return True
    return False


def round_summary(bodies: list, runs=None, since=None, cap=None) -> dict:
    """Counts over the Rounds tables of the given note texts. runs, when given, names each text
    (and gives the fallback day for since: the date at the start of the run id). With cap, also
    the runs and the rounds above that round cap: round k is above it when K of round k (cap_rounds
    of the note body, also the rounds before since; one parse per note) is above the cap. A text
    whose frontmatter cannot be read proves nothing: K = k, as for run-round and review. A round
    key that is not a number never counts."""
    keys = CAUSES + (MIXED, UNRECORDED)
    out = {"run_notes": 0, "rounds": 0, "rows": 0, "recorded_rounds": 0, "recorded_rows": 0,
           "unrecorded_rounds": 0, "unrecorded_rows": 0, "avoidable_rounds": 0, "avoidable_rows": 0,
           "rounds_per_cause": {c: 0 for c in keys}, "rows_per_cause": {c: 0 for c in CAUSES + (UNRECORDED,)},
           "verdicts": {v: 0 for v in VERDICTS}, "reviewers": {}, "malformed_rows": 0, "per_run": []}
    if cap is not None:
        out.update(runs_over_cap=0, rounds_over_cap=0)
    for i, body in enumerate(bodies):
        fallback = valid_day(runs[i][:10]) if runs is not None else None
        rounds, bad = counted_rounds(body, since, fallback)
        out["malformed_rows"] += bad
        if cap is not None:
            keys = [k for k in rounds if isinstance(k, int)]
            try:  # the cap reads the body of the note, as run-round and review do
                ks = cap_rounds(parse_note(body, "")[1], max(keys, default=0))
            except UNREADABLE:  # proves nothing: K = k
                ks = [(k, "unread") for k in range(1, max(keys, default=0) + 1)]
            over = sum(1 for k in keys if ks[k - 1][0] > cap)
            out["rounds_over_cap"] += over
            out["runs_over_cap"] += over > 0
        avoidable = 0
        for rs in rounds.values():
            cause = round_cause(rs)
            out["rounds_per_cause"][cause] += 1
            if cause == UNRECORDED:
                out["unrecorded_rounds"] += 1
            else:
                out["recorded_rounds"] += 1
                causes = {r["cause"] for r in rs if r["cause"] and r["cause"] != "no_verdict"} or {"no_verdict"}
                avoidable += all(c in AVOIDABLE for c in causes)
            for r in rs:
                out["rows"] += 1
                if not r["cause"]:
                    out["unrecorded_rows"] += 1
                    out["rows_per_cause"][UNRECORDED] += 1
                    continue
                out["recorded_rows"] += 1
                out["rows_per_cause"][r["cause"]] += 1
                out["avoidable_rows"] += r["cause"] in AVOIDABLE
                out["verdicts"][r["verdict"]] += 1
                who = out["reviewers"].setdefault(r["reviewer"], {
                    "reviewer": r["reviewer"], "rows": 0, "avoidable_rows": 0, "findings": 0, "held": 0,
                    "refuted": 0, "verdicts": {v: 0 for v in VERDICTS}})
                who["rows"] += 1
                who["avoidable_rows"] += r["cause"] in AVOIDABLE
                who["verdicts"][r["verdict"]] += 1
                for k in ("findings", "held", "refuted"):
                    who[k] += r[k] or 0
        out["rounds"] += len(rounds)
        out["avoidable_rounds"] += avoidable
        out["run_notes"] += bool(rounds)
        if runs is not None:
            out["per_run"].append({"run": runs[i], "rounds": len(rounds), "avoidable_rounds": avoidable,
                                   **({} if cap is None else {"over_cap": over})})
    for who in out["reviewers"].values():
        checked = who["held"] + who["refuted"]
        who["refuted_share"] = round(who["refuted"] / checked, 3) if checked else None
    out["reviewers"] = sorted(out["reviewers"].values(), key=lambda w: (-w["rows"], w["reviewer"]))
    return out


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def share(part: int, whole: int) -> str:
    return f" ({round(100 * part / whole)}%)" if whole else ""


def printable(s: str) -> str:
    """Text from a note, safe to print: no control character can move the cursor or change colour."""
    return "".join(c if c.isprintable() else "?" for c in s)


def avoidable_lines(s: dict) -> list:
    """The two share lines. A share counts recorded rounds and rows only: a round with no cause
    could be avoidable or not, so it is left out of both sides."""
    out = []
    for part, whole, gap, word in ((s["avoidable_rounds"], s["recorded_rounds"], s["unrecorded_rounds"], "round"),
                                   (s["avoidable_rows"], s["recorded_rows"], s["unrecorded_rows"], "row")):
        line = f"avoidable {word}s: {part} of {whole} recorded{share(part, whole)}"
        if gap:
            line += f"; {plural(gap, word)} with no cause not counted"
        out.append(line)
    return out + [f"rule: {AVOIDABLE_RULE}"]


def cause_lines(s: dict) -> list:
    return [f"  {c:<22} {n}" for c, n in s["rounds_per_cause"].items() if n]


def rounds_lines(s: dict) -> list:
    """The rounds part of the run-close output. [] when the note has no round row."""
    if not s["rows"] and not s["malformed_rows"]:
        return []
    out = [f"rounds: {s['rounds']} ({plural(s['rows'], 'row')})"] + cause_lines(s)
    if s["malformed_rows"]:
        out.append(f"  ({s['malformed_rows']} malformed round row(s) not counted; run lint)")
    return out + avoidable_lines(s)


def close_line(line: str) -> str:
    """A table line that ends with an unescaped '|', so cells can be added after it."""
    line = line.rstrip()
    return line if line.endswith("|") and not line.endswith("\\|") else line + " |"


def ensure_rounds_table(body: str) -> str:
    """The body with a Rounds table that has every column of ROUND_COLS.

    Hand rows are never changed, dropped or moved. A missing column goes at the END of the header,
    after any cells that a hand row already has there, so a shorter hand row only gets empty cells
    (a Markdown table allows that) and no hand cell is read as a cause."""
    found = rounds_block(body)
    if found is None:  # no Rounds section: add one before Timing, else at the end
        timing = section_span(body, "Timing")
        if timing:
            return body[:timing[0]] + "## Rounds\n" + ROUNDS_HEAD + "\n" + body[timing[0]:]
        return body.rstrip("\n") + "\n\n## Rounds\n" + ROUNDS_HEAD
    span, lines, first, end = found
    if first is None:  # the heading is there but no table: start the table under the heading
        lines[1:1] = ROUNDS_HEAD.rstrip("\n").split("\n")
        return body[:span[0]] + "\n".join(lines) + body[span[1]:]
    header = split_cells(lines[first])
    missing = [c for c in ROUND_COLS if c not in header]
    if not missing:
        return body
    width = max(len(split_cells(lines[n])) for n in range(first, end))
    extra = [""] * (width - len(header)) + missing
    lines[first] = close_line(lines[first]) + "".join(f" {c} |" for c in extra)
    if first + 1 < end and is_separator(split_cells(lines[first + 1])):
        lines[first + 1] = close_line(lines[first + 1]) + "---|" * len(extra)
    else:  # no separator line: add one, or the header would read as a data row
        lines.insert(first + 1, "|" + "---|" * (len(header) + len(extra)))
    return body[:span[0]] + "\n".join(lines) + body[span[1]:]


def table_line(cells: list) -> str:
    return "| " + " | ".join(cells) + " |"


def refuse_round(why: str):
    """A refusal under the ledger lock: by then the lock file or the activity log can exist, so the
    text says only that the round is not recorded."""
    raise InputRefused(f"{why}. The round was not recorded.")


def replace_target(body: str, n: int, reviewer: str):
    """The row that run-round --replace changes: the last good row of this round and reviewer."""
    _, rows = parse_rows(body)
    me = {"key": n, "reviewer": reviewer}
    mine = [r for r in rows if not r["bad"] and same_reviewer(r, me)]
    return mine[-1] if mine else None


def row_note(body: str, row: dict) -> str:
    """The Note cell of one parsed row ("" when the table has no Note column or the row is short)."""
    header = split_cells(rounds_block(body)[1][rounds_block(body)[2]])
    i = header.index("Note") if "Note" in header else None
    return row["cells"][i] if i is not None and i < len(row["cells"]) else ""


def replaced_note(body: str, n: int, reviewer: str) -> str:
    """The Note cell of the row that --replace changes ("" when there is no such row)."""
    target = replace_target(body, n, reviewer)
    return row_note(body, target) if target is not None else ""


def has_reason(note: str) -> bool:
    """The one test for an over-cap reason: the Note starts with OVER_CAP_MARK, which only
    --over-cap writes. Other text (also "over cap: ..." from before the round cap) is no reason."""
    return note.startswith(fo_policy.OVER_CAP_MARK)


def kept_reason(path: str, n: int, reviewer: str) -> bool:
    """Read only, no lock: True when the row that --replace would change has an over-cap reason.
    A note that cannot be read has none."""
    try:
        return has_reason(replaced_note(read_note(path)[1], n, reviewer))
    except UNREADABLE:
        return False


def cap_check(n: int, k: int, why, cap: int, profile: str, reason, kept: bool, run: str,
              locked: bool = False) -> None:
    """The one rule of the round cap: round n is above it when K (cap_round: k, why) is above the
    cap, and then it needs a reason, from --over-cap now or kept in the row that --replace changes.
    Else STOP (InputRefused). The check before the lock writes nothing; the check under the lock
    is the one that counts, and by then the lock file or the activity log can exist, so its text
    says only that the round is not recorded."""
    if k > cap and reason is None and not kept:
        tail = " The round was not recorded." if locked else " Nothing was written."
        raise InputRefused(fo_policy.STOP_TEXT.format(n=n, cap=cap, profile=profile) + " "
                           + fo_policy.count_text(n, run, k, why, cap) + tail)


def write_round_row(body: str, a, n: int, values: dict) -> tuple:
    """(new body, number of rows whose cause changed) with this reviewer's row added or replaced.

    Refuses (nothing written) a repeat, a second cause in one round, final_approve with a row that
    does not approve, and any round after a final_approve round."""
    body = ensure_rounds_table(body)
    span, lines, first, end = rounds_block(body)
    header = split_cells(lines[first])
    _, rows = parse_rows(body)
    rows = [r for r in rows if not r["bad"]]
    me = {"key": n, "reviewer": values["Reviewer"]}
    mine = [r for r in rows if same_reviewer(r, me)]
    target = mine[-1] if (a.replace and mine) else None  # the same row that replace_target() picks
    if a.replace and target is None:
        refuse_round(f"round {n} has no row for this reviewer to replace. Leave out --replace to add one")
    if not a.replace and mine and norm_verdict(mine[-1]["verdict"]) != "no_verdict":
        refuse_round(f"round {n} already has a row for this reviewer. Pass --replace to change that row."
                        " Only a rerun after a no_verdict row adds a second row")
    others = [r for r in rows if r["round"] == n and r is not target and r["cause"]
              and r["cause"] != "no_verdict"]
    cause = values["Cause"]
    moved = []
    if cause != "no_verdict":
        moved = [r for r in others if r["cause"] != cause]
        if moved and not a.replace:
            refuse_round(f"round {n} has cause {moved[0]['cause']}, not {cause}. The cause belongs to the round:"
                            " every row of it has the same cause. To change the cause of the round, pass --replace:"
                            " every row of the round then gets the new cause")
        if cause == "final_approve" and any(r["verdict"] != "approve" for r in others):
            refuse_round(f"--cause final_approve needs every row of round {n} to approve")
    later = sorted({r["round"] for r in rows if r["round"] is not None and r["round"] > n})
    if cause == "final_approve" and later:
        refuse_round(f"--cause final_approve is only for the last round, and a later round exists (round {later[0]})")
    finals = sorted({r["round"] for r in rows if r["cause"] == "final_approve" and r["round"] is not None
                     and r["round"] < n})
    if finals:
        f = finals[0]
        refuse_round(f"round {f} has cause final_approve, so no round can follow it. If round {f} found"
                        f" defects that you then fixed, change its cause first: run-round {a.id} --round {f}"
                        " --reviewer <id> --verdict approve --cause <cause> --held <count> --replace")
    for r in moved:
        cells = list(r["cells"]) + [""] * (len(header) - len(r["cells"]))
        cells[header.index("Cause")] = cause
        lines[r["n"]] = table_line(cells)
    if target is not None:
        cells = list(target["cells"]) + [""] * (len(header) - len(target["cells"]))
        for i, h in enumerate(header):
            if h in values:
                cells[i] = values[h]
        lines[target["n"]] = table_line(cells)
    else:
        lines.insert(end, table_line([values.get(h, "") for h in header]))
    return body[:span[0]] + "\n".join(lines) + body[span[1]:], len(moved)


def cmd_run_round(a):
    cap, profile = round_cap()  # first: a bad FO_PROFILE stops before any work
    if a.verdict not in VERDICTS:
        raise InputRefused(f"--verdict must be one of {list(VERDICTS)}")
    if a.cause not in CAUSES:
        raise InputRefused(f"--cause must be one of {list(CAUSES)}")
    n = parse_round(a.round)
    if n is None:
        raise InputRefused(f"--round must be a whole number of 1 or more (at most {MAX_ROUND})")
    reviewer = one_line(a.reviewer).replace("|", "/")  # a pipe would add a cell and break the table
    if not reviewer:
        raise InputRefused("--reviewer is empty: give the exact model id that answered")
    counts = {}
    for k in ("findings", "held", "refuted", "introduced", "preexisting"):
        raw = getattr(a, k)
        counts[k] = None if raw is None else parse_whole(raw, 0, 999999)
        if raw is not None and counts[k] is None:
            raise InputRefused(f"--{k} must be a whole number of 0 or more")
    if counts["findings"] is not None and (counts["held"] or 0) + (counts["refuted"] or 0) > counts["findings"]:
        raise InputRefused("--held plus --refuted is more than --findings")
    if (counts["introduced"] is None) != (counts["preexisting"] is None):
        raise InputRefused("--introduced and --preexisting go together: give both, for example --introduced 2"
                           " --preexisting 0")
    if counts["findings"] is not None and counts["introduced"] is not None \
            and counts["introduced"] + counts["preexisting"] > counts["findings"]:
        raise InputRefused("--introduced plus --preexisting is more than --findings")
    why = rule_problem(n, a.verdict, a.cause, counts["held"], dash="--")
    if why:
        raise InputRefused(why)
    reason = None
    if a.over_cap is not None:
        reason = one_line(a.over_cap).replace("|", "/")
        if cap is None:
            raise InputRefused("--over-cap is only for a round above the round cap, and no round cap is set")
    note = one_line(a.note).replace("|", "/") if a.note else ""
    if note.startswith(fo_policy.OVER_CAP_MARK.strip()):
        raise InputRefused(f"--note must not start with '{fo_policy.OVER_CAP_MARK.strip()}': only --over-cap "
                           "writes that marker")
    values = {"Round": str(n), "Reviewer": reviewer, "Verdict": a.verdict, "Cause": a.cause, "Date": today()}
    for k in ("findings", "held", "refuted"):
        if counts[k] is not None:
            values[k.capitalize()] = str(counts[k])
    if counts["introduced"] is not None:
        values["Introduced / pre-existing"] = f"{counts['introduced']} / {counts['preexisting']}"
    if a.fix_design is not None:
        values["Fix design given"] = a.fix_design
    if note:
        values["Note"] = note
    p = os.path.join(RUNS, f"fo-run-{a.id}.md")
    above, why = False, None
    if cap is not None:  # decided before the ledger lock, the vault check and the log (read only)
        k, why = cap_round_of(a.id, n)  # a note that proves nothing gives K = n
        above = k > cap
        if reason is not None and not above and not a.replace:  # a --replace can need it (below)
            raise InputRefused(f"--over-cap is only for a round above the round cap {cap}")
        if above and reason is None:
            cap_check(n, k, why, cap, profile, reason, a.replace and kept_reason(p, n, reviewer), a.id)
    # With a cap, every refusal that depends only on the arguments and the note comes before the
    # vault check (require_vault), still under the lock: none of them can turn into an event.
    with FolderLock(vault=cap is None):
        ensure_run(a.id)
        try:
            meta, body = read_note(p)
        except UNREADABLE:
            if cap is not None:  # proves nothing: K = n. A cap stop is a refusal (no event).
                cap_check(n, n, "the run note cannot be read", cap, profile, reason, False, a.id, locked=True)
                if reason is not None and n <= cap:
                    refuse_round(f"--over-cap is only for a round above the round cap {cap}")
            raise  # else the failure of the reference build
        # One rule for the reason: a row has one only when its Note starts with OVER_CAP_MARK, and
        # only --over-cap writes that marker. A replaced row keeps its reason whatever the cap is
        # now, and new text goes after it. The count under the lock decides: the note can have
        # changed since the read before the lock.
        old = replaced_note(body, n, reviewer) if a.replace else ""
        kept = has_reason(old)
        if cap is not None:
            k, why = cap_round(body, n)
            above = k > cap
            cap_check(n, k, why, cap, profile, reason, kept, a.id, locked=True)
        if kept:
            values["Note"] = "; ".join([old] + [x for x in (reason, note) if x])
        elif reason is not None:  # --replace keeps the old Note when no --note is given
            rest = note or old
            values["Note"] = fo_policy.OVER_CAP_MARK + reason + (f"; {rest}" if rest else "")
        new, moved = write_round_row(body, a, n, values)
        if cap is not None:
            # A --replace that turns a fix round into a round that is not one, below a later round,
            # lowers the count of every later round. It needs a fresh --over-cap: a stored marker
            # authorizes only an ordinary correction. The highest round is a correction.
            down = a.replace and maybe_fix_round(body, n) and not maybe_fix_round(new, n) and later_round(body, n)
            if down and reason is None:
                refuse_round(f"round {n} was a fix round and a later round exists: this --replace lowers the"
                             " fix-round count of the later rounds. To change it, pass --over-cap \"REASON\"")
            if reason is not None and not above and not down:
                refuse_round(f"--over-cap is only for a round above the round cap {cap}, or for a --replace"
                             " that removes a fix round below a later round")
            require_vault()  # a ledger that cannot be used: a plain SystemExit (ok=false), as before
        meta["updated"] = today()
        atomic_write(p, render(meta, new))
        log_entry(f"frontier-orchestration run {a.id} round {n}",
                  [f"Run: {run_link(a.id)}", f"Reviewer: {reviewer}", f"Verdict: {a.verdict}", f"Cause: {a.cause}"]
                  + (["Replaced: yes"] if a.replace else []) + (["Over cap: yes"] if above else []))
    if why:  # one line, once, from the snapshot under the lock that decided; best effort
        fo_policy.notice(fo_policy.count_text(n, a.id, k, why, cap))
    print(a.id, "round", n, a.verdict, a.cause)
    if above:
        print(f"over cap: round {n} is above the round cap {cap} (profile {profile})")
    if moved:
        print(f"round {n} cause is now {a.cause} on {plural(moved + 1, 'row')}")


DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)


def cmd_rounds(a):
    """Read only: no lock, no write, no log entry. A round counts by the newest Date of its rows;
    a round with no Date (a hand row) counts by the date in the run id (the day the run started)."""
    cap, profile = round_cap()  # first: a bad FO_PROFILE stops before any work
    since = None
    if a.since is not None:
        since = valid_day(a.since)
        if since is None:
            raise InputRefused("--since must be a date YYYY-MM-DD, for example 2026-11-13")
    names = sorted(f for f in os.listdir(RUNS) if f.startswith("fo-run-") and f.endswith(".md")) \
        if os.path.isdir(RUNS) else []
    bodies, runs, unreadable = [], [], 0
    for name in names:
        try:
            with open(os.path.join(RUNS, name), encoding="utf-8-sig") as f:
                bodies.append(f.read())
        except (OSError, UnicodeDecodeError):
            unreadable += 1
            continue
        runs.append(name[len("fo-run-"):-len(".md")])
    s = round_summary(bodies, runs, since, cap)
    over = {"max_rounds": cap, "profile": profile,
            "runs_over_cap": s.pop("runs_over_cap", None), "rounds_over_cap": s.pop("rounds_over_cap", None)}
    top = sorted((r for r in s.pop("per_run") if r["rounds"]), key=lambda r: (-r["rounds"], r["run"]))[:5]
    if a.json:
        d = {"since": since}
        d.update(s)
        d.update({"avoidable_causes": list(AVOIDABLE), "avoidable_rule": AVOIDABLE_RULE,
                  "avoidable_round_share": round(s["avoidable_rounds"] / s["recorded_rounds"], 3)
                  if s["recorded_rounds"] else None,
                  "avoidable_row_share": round(s["avoidable_rows"] / s["recorded_rows"], 3)
                  if s["recorded_rows"] else None,
                  "unreadable_notes": unreadable, "top_runs": top})
        d.update(over)
        print(json.dumps(d, indent=1))
        return
    where = f"since {since}" if since else "in all run notes"
    print(f"rounds {where}: {plural(s['run_notes'], 'run note')}, {plural(s['rounds'], 'round')}, "
          f"{plural(s['rows'], 'row')}")
    print("rounds per cause:" + ("" if s["rounds"] else " none"))
    for line in cause_lines(s):
        print(line)
    if s["malformed_rows"]:
        print(f"  ({s['malformed_rows']} malformed round row(s) not counted; run lint)")
    if unreadable:
        print(f"  ({unreadable} run note(s) could not be read)")
    for line in avoidable_lines(s):
        print(line)
    if cap is not None:
        print(f"over the round cap {cap} (profile {profile}): "
              f"{plural(over['runs_over_cap'], 'run')}, {plural(over['rounds_over_cap'], 'round')}")
    if s["recorded_rows"]:
        print("verdicts (recorded rows): " + ", ".join(f"{v} {n}" for v, n in s["verdicts"].items()))
        print("per reviewer (recorded rows):")
        for w in s["reviewers"]:
            print(f"  {printable(w['reviewer'])}: {plural(w['rows'], 'row')} ({w['avoidable_rows']} avoidable);"
                  f" findings {w['findings']}, held {w['held']}, refuted {w['refuted']}"
                  f"{share(w['refuted'], w['held'] + w['refuted'])}; "
                  + ", ".join(f"{v} {n}" for v, n in w["verdicts"].items()))
    if top:
        print("runs with the most rounds:")
        for r in top:
            print(f"  {r['rounds']}  {r['run']} ({r['avoidable_rounds']} avoidable)")


# ---------- init ----------

HUB = """---
type: hub
title: frontier-orchestration ledger
tags: ["frontier-orchestration"]
---

# frontier-orchestration ledger

Lessons earned by orchestrating models, one note per lesson (`lessons/`) and per run (`runs/`).
Write notes only through `fo.py lessons`; it computes each lesson's status from its runs.

- Before a run: `fo.py lessons recall --tags <kind>,<project>` and read `reviewer-priors.md`.
- During a run: `fo.py lessons run-new ...`, fill the Routing table, and record each review round
  only with `fo.py lessons run-round` (one row per reviewer, with the cause of the round).
  Do not add round rows by hand. To change a row, run `run-round` again with `--replace`.
- After a run: answer the retro questions, then `reinforce`, `contradict` or `add`, `run-close`, `lint`.
"""

PRIORS = """---
type: priors
title: reviewer priors
tags: ["frontier-orchestration"]
---

# Reviewer priors

Measured hit rates per model x artefact kind. One row per run. Count a finding as held only after
you opened the cited file. Use the exact model id that answered.

| Date | Run | Reviewer (exact id) | Artefact kind | Findings | Held | Refuted | Notes |
|---|---|---|---|---|---|---|---|
"""


def cmd_init(_a):
    with FolderLock():
        made = []
        for name, text in (("README.md", HUB), ("reviewer-priors.md", PRIORS)):
            p = os.path.join(ROOT, name)
            if not os.path.exists(p):
                atomic_write(p, text)
                made.append(name)
    print(f"ledger: {ROOT}")
    print(f"log:    {LOG}")
    print("created: " + (", ".join(made) if made else "nothing (already there)"))


# ---------- lint ----------

def tokens(s: str) -> set:
    return {w for w in re.findall(r"\w+", s.lower()) if len(w) > 3}


def overlap(r1: str, r2: str) -> float:
    t, u = tokens(r1), tokens(r2)
    return len(t & u) / len(t | u) if t and u else 0.0


def similar(rule: str):
    best = None
    for _, meta, _ in all_lessons():
        if meta.get("status") == "retired":
            continue
        j = overlap(rule, str(meta.get("rule", "")))
        if j >= 0.6 and (best is None or j > best[1]):
            best = (meta["id"], j)
    return best


def lint_run_tables(run_files) -> int:
    """Check the Timing and Rounds rows of every run note. A note with no Timing section is fine.

    A Rounds row with a cause must have a valid cause, round and verdict, and keep the cause rules
    (rule_problem and table_problems). Rows with no cause (old notes, hand rows) only get a hint:
    they stay valid and count as unrecorded."""
    problems = 0
    for name in sorted(f for f in run_files if f.startswith("fo-run-") and f.endswith(".md")):
        p = os.path.join(RUNS, name)
        try:
            with open(p, encoding="utf-8-sig") as f:
                body = f.read()
        except (OSError, UnicodeDecodeError) as e:
            print(f"{p}: cannot read: {getattr(e, 'strerror', None) or type(e).__name__}"); problems += 1
            continue
        for n, cells in timing_rows(body):
            why = timing_problem(cells)
            if why:
                print(f"{p}: timing row (line {n} of the Timing section) {why}"); problems += 1
        header, rows = parse_rows(body)
        for lines, why in table_problems(rows):
            where = (f" ({'line' if len(lines) == 1 else 'lines'} {', '.join(map(str, lines))} of the Rounds"
                     " section)") if lines else ""
            print(f"{p}: round row{where} {why}"); problems += 1
        unrecorded = sum(1 for r in rows if not r["cause"])
        if unrecorded and "Cause" not in header:
            print(f"hint: {p}: {unrecorded} round row(s) and no Cause column; `rounds` counts them as "
                  f"{UNRECORDED}. Record new rounds with run-round: it adds the column.")
        elif unrecorded:
            print(f"hint: {p}: {unrecorded} round row(s) with no cause; `rounds` counts them as {UNRECORDED}."
                  " To give one a cause, run run-round with --replace for its round and reviewer.")
    return problems


def cmd_lint(_a):
    errors = []
    ls = all_lessons(errors)
    problems = len(errors)
    for e in errors:
        print(e)
    seen = {}
    run_files = set(os.listdir(RUNS)) if os.path.isdir(RUNS) else set()
    for p, meta, body in ls:
        lid = meta["id"] or "?"
        if not ID_RE.match(lid):
            print(f"{p}: bad id {lid!r}"); problems += 1
        if lid in seen:
            print(f"{p}: duplicate id {lid} (also {seen[lid]})"); problems += 1
        seen[lid] = p
        if not meta.get("rule"):
            print(f"{lid}: no rule"); problems += 1
        if meta.get("kind") not in KINDS:
            print(f"{lid}: bad kind {meta.get('kind')}"); problems += 1
        for k in LIST_KEYS:
            if k in meta and not isinstance(meta[k], list):
                print(f"{lid}: {k} is not a list"); problems += 1
        if not re.search(r"(?m)^## Evidence[ \t]*\n- ", body):
            print(f"{lid}: no evidence line"); problems += 1
        both = set(meta.get("runs", [])) & set(meta.get("contradicted_by", []))
        if both:
            print(f"{lid}: runs both confirm and contradict: {sorted(both)}"); problems += 1
        for r in list(meta.get("runs", [])) + list(meta.get("contradicted_by", [])):
            if not RUN_RE.fullmatch(str(r)):
                print(f"{lid}: bad run id {r!r}"); problems += 1
            elif f"fo-run-{r}.md" not in run_files:
                print(f"{lid}: run note missing for {r}"); problems += 1
        if meta.get("status") != "retired" and meta.get("status") != status_of(meta):
            print(f"{lid}: status {meta.get('status')} but counts say {status_of(meta)}"); problems += 1
    live = [m for _, m, _ in ls if m.get("status") != "retired"]
    for i, m1 in enumerate(live):
        for m2 in live[i + 1:]:
            if overlap(str(m1.get("rule", "")), str(m2.get("rule", ""))) >= 0.6:
                print(f"near-duplicate rules: {m1['id']} / {m2['id']}"); problems += 1
    problems += lint_run_tables(run_files)
    print(f"{len(ls)} lessons, {problems} problem(s)")
    return 1 if problems else 0


# Subcommands that the pinned telemetry schema 5 does not list. Their fo_lessons event goes out
# without a subcommand field (fo_telemetry.clean drops a value outside the closed list).
NOT_IN_SCHEMA = ("run-round", "rounds")

SUBCOMMANDS = {
    "recall": "list the lessons that apply: confirmed first, then disputed, then candidates",
    "add": "add a new lesson, with the run and the evidence behind it",
    "reinforce": "record a run that confirms a lesson",
    "contradict": "record a run that contradicts a lesson",
    "retire": "retire a lesson, with the reason",
    "run-new": "start a run note",
    "run-time": "record the wall-clock seconds of one stage of a run",
    "run-round": "record one reviewer's verdict in one review round, with the cause of the round",
    "run-close": "close a run note",
    "rounds": "count review rounds per cause over all run notes (read only)",
    "lint": "check every note in the ledger",
    "init": "set up the ledger folder",
}


DESCRIPTIONS = {
    "run-time": """record the wall-clock seconds of one stage of a run

Purpose: find the slowest stage before you change the process. Each call adds one row
to the Timing table of the run note. run-close prints the total, the seconds per stage
and the slowest stage.

Stages: """ + ", ".join(STAGES) + """

Example (a run with three stages):
  fo.py lessons run-time 2026-11-20-demo-cache --stage write --seconds 540
  fo.py lessons run-time 2026-11-20-demo-cache --stage review --seconds 1260 --note "2 rounds"
  fo.py lessons run-time 2026-11-20-demo-cache --stage verify --seconds 300
  fo.py lessons run-close 2026-11-20-demo-cache""",
    "run-round": """record one reviewer's verdict in one review round, with the cause of the round

Purpose: count which review rounds were avoidable. Call it once per reviewer per round, as
the round ends. Several reviewers in one round are several rows with the same --round.
Each call adds one row, with today's date, to the Rounds table of the run note. Do not add
round rows by hand. run-close and `rounds` print the rounds per cause and the avoidable rounds.

A second row for the same round and reviewer is refused (a retry cannot count twice). Pass
--replace to change that row: values you give replace its cells, the other cells stay.

The round cap (fo.py policy; default 6) counts fix rounds: the earlier rounds of this run note
with a request_changes row or a held finding (--held above 0). An approve round with Held 0,
such as one check per round, never counts. The cap uses this count only when the run note
proves it: the Rounds section is the table that run-round writes and nothing else (no code
fence or HTML comment before its end), every earlier round has a row with a verdict, and every approve row of those rounds has a Held number.
So pass --held on every approve row (0 for a clean round). Else the cap counts the round
number, and one stderr line says why; the note is not refused for that. A missing row of a
second reviewer cannot be seen. A round is above the cap when K (the fix-round count plus 1, or
the round number) is above it: it is refused with a STOP message unless you pass --over-cap
"REASON". The reason goes into the Note cell as "[fo:over-cap] REASON"; only --over-cap writes
that marker, and only it counts as a reason. A --replace of such a row keeps that Note and does
not need the reason again. Other text, such as "over cap: ...", is no reason. A --replace that
turns a fix round into a round that is not one, while a later round exists, needs a fresh
--over-cap "REASON": a stored marker does not authorize it.

Verdicts: """ + ", ".join(VERDICTS) + """

Causes (what the round found):
""" + "\n".join(f"  {c:<22} {CAUSE_HELP[c]}" for c in CAUSES) + """

Rules:
""" + "\n".join("  " + line for line in CAUSE_RULES) + """

Avoidable causes: """ + ", ".join(AVOIDABLE) + """.
Rule: """ + AVOIDABLE_RULE + """.

Example (two reviewers, three rounds):
  fo.py lessons run-round 2026-11-20-demo-cache --round 1 --reviewer codex:gpt-6.1-sol \\
      --verdict request_changes --cause first_review --findings 3 --held 2 --refuted 1 \\
      --introduced 2 --preexisting 0 --fix-design yes
  fo.py lessons run-round 2026-11-20-demo-cache --round 1 --reviewer gemini-3-pro \\
      --verdict approve --cause first_review --findings 0 --held 0
  fo.py lessons run-round 2026-11-20-demo-cache --round 2 --reviewer codex:gpt-6.1-sol \\
      --verdict request_changes --cause fix_regression --findings 1 --held 1
  fo.py lessons run-round 2026-11-20-demo-cache --round 2 --reviewer gemini-3-pro \\
      --verdict approve --cause fix_regression --findings 0 --held 0
  fo.py lessons run-round 2026-11-20-demo-cache --round 3 --reviewer codex:gpt-6.1-sol \\
      --verdict approve --cause final_approve --held 0
  fo.py lessons run-round 2026-11-20-demo-cache --round 3 --reviewer gemini-3-pro \\
      --verdict approve --cause final_approve --held 0""",
    "rounds": """count review rounds per cause over all run notes (read only)

Purpose: the week review. Prints the rounds per cause, the avoidable rounds, the verdicts,
the counts per reviewer (rows, avoidable rows, findings, held, refuted) and the runs with
the most rounds. With --since, a round counts when the newest Date of its rows is that
day or later; a round with no Date (a hand row) counts by the date in its run id.

The avoidable shares count recorded rounds and rows only. Rows with no cause (old notes,
hand rows) count as """ + UNRECORDED + """: the output says how many, and they are in neither
side of a share.

It also prints the runs and the rounds above the round cap in effect (fo.py policy). A round is
above it when its K is above the cap: the fix rounds before it plus 1 when the whole run note
(also the rows before --since) proves that count, else its round number.

Rule: """ + AVOIDABLE_RULE + """.

Example:
  fo.py lessons rounds --since 2026-11-13
  fo.py lessons rounds --since 2026-11-13 --json""",
}


def parser() -> tuple:
    """(the lessons parser, {subcommand: its parser})."""
    ap = argparse.ArgumentParser(prog="fo.py lessons", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    subs = {name: sub.add_parser(name, help=text, description=DESCRIPTIONS.get(name, text),
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
            for name, text in SUBCOMMANDS.items()}
    r = subs["recall"]; r.add_argument("--tags", help="comma list of tags or kinds; any match counts")
    r.add_argument("--kind", help="only lessons of this kind")
    r.add_argument("--all", action="store_true", help="also show candidate lessons (retired ones never show)")
    r.add_argument("--limit", type=lambda s: max(0, int(s)), default=0, help="0 = no limit (default)")
    ad = subs["add"]
    for k in ("slug", "rule", "why", "kind", "tags", "run", "evidence"):
        ad.add_argument(f"--{k}", required=True, help="one of: " + ", ".join(KINDS) if k == "kind" else None)
    ad.add_argument("--source"); ad.add_argument("--apply"); ad.add_argument("--force", action="store_true")
    for name in ("reinforce", "contradict"):
        b = subs[name]; b.add_argument("id"); b.add_argument("--run", required=True)
        b.add_argument("--evidence", required=True); b.add_argument("--source")
        b.add_argument("--unretire", action="store_true")
    rt = subs["retire"]; rt.add_argument("id"); rt.add_argument("--reason", required=True); rt.add_argument("--run")
    rn = subs["run-new"]
    for k in ("id", "project", "artefact", "title"):
        rn.add_argument(f"--{k}", required=True)
    tm = subs["run-time"]; tm.add_argument("id")
    tm.add_argument("--stage", required=True, help="one of: " + ", ".join(STAGES))
    tm.add_argument("--seconds", required=True, help="wall-clock seconds, a number >= 0 (one decimal kept)")
    tm.add_argument("--note", default="", help="free text, folded to one line")
    rr = subs["run-round"]; rr.add_argument("id")
    rr.add_argument("--round", required=True, help="the round number, 1 or more")
    rr.add_argument("--reviewer", required=True, help="the exact model id that answered")
    rr.add_argument("--verdict", required=True, help="one of: " + ", ".join(VERDICTS))
    rr.add_argument("--cause", required=True, help="one of: " + ", ".join(CAUSES))
    for k in ("findings", "held", "refuted"):
        rr.add_argument(f"--{k}", help="a whole number, 0 or more")
    rr.add_argument("--introduced", help="how many findings the change introduced (give with --preexisting)")
    rr.add_argument("--preexisting", help="how many findings were there before the change (give with --introduced)")
    rr.add_argument("--fix-design", dest="fix_design", choices=("yes", "no"),
                    help="did the driver state the fix design before the fix")
    rr.add_argument("--note", help="free text, folded to one line")
    rr.add_argument("--replace", action="store_true",
                    help="change this reviewer's row in this round; a new cause changes every row of the round")
    rr.add_argument("--over-cap", dest="over_cap",
                    help="the reason to record a round above the round cap of fix rounds (stored in Note after "
                         "'[fo:over-cap]')")
    subs["run-close"].add_argument("id")
    rd = subs["rounds"]; rd.add_argument("--since", help="only rounds of this day or later (YYYY-MM-DD)")
    rd.add_argument("--json", action="store_true", help="print the counts as JSON")
    return ap, subs


def help_text(name: str) -> str:
    """The help of one subcommand. Builds a parser only: no ledger, file or network access."""
    return parser()[1][name].format_help().rstrip()


def main(argv=None, stats=None) -> int:
    """Run one lessons command. stats (for fo.py telemetry) gets "subcommand" only after the
    command line parsed, and the detail keys only after the work that they describe."""
    stats = {} if stats is None else stats
    ap, subs = parser()
    a = ap.parse_args(argv)
    if a.cmd == "run-round":  # the one rule for flag values (fo_args), before any work
        acts = subs["run-round"]._actions
        try:
            fo_args.parse(sys.argv[1:] if argv is None else argv,
                          tuple(o for x in acts if x.nargs != 0 for o in x.option_strings),
                          tuple(o for x in acts if x.nargs == 0 for o in x.option_strings), command="lessons run-round")
        except fo_args.ArgError as e:
            raise InputRefused(str(e))
    stats["subcommand"] = a.cmd
    try:
        if a.cmd == "recall":
            cmd_recall(a, stats)
        elif a.cmd == "add":
            cmd_add(a)
        elif a.cmd == "reinforce":
            bump(a, contra=False)
        elif a.cmd == "contradict":
            bump(a, contra=True)
        elif a.cmd == "retire":
            cmd_retire(a)
        elif a.cmd == "run-new":
            cmd_run_new(a)
        elif a.cmd == "run-time":
            cmd_run_time(a, stats)
        elif a.cmd == "run-round":
            cmd_run_round(a)
        elif a.cmd == "run-close":
            cmd_run_close(a, stats)
        elif a.cmd == "rounds":
            cmd_rounds(a)
        elif a.cmd == "lint":
            return cmd_lint(a)
        elif a.cmd == "init":
            cmd_init(a)
    except NoteError as e:
        raise SystemExit(f"refused: {e}. Fix the note by hand (inline or block lists only), then retry.")
    return 0
