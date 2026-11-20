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
               [--findings N] [--held N] [--refuted N] [--note "..."]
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

ROOT = LESSONS = RUNS = LOG = ""
LOG_INSIDE = True
LOG_HEADER = "# frontier-orchestration ledger log\n\nNewest entries first.\n\n"


def configure(root: str, log: str) -> None:
    """Point the ledger at a folder. Called by fo.py before any command."""
    global ROOT, LESSONS, RUNS, LOG, LOG_INSIDE
    ROOT = os.path.abspath(os.path.expanduser(root))
    LESSONS = os.path.join(ROOT, "lessons")
    RUNS = os.path.join(ROOT, "runs")
    LOG = os.path.abspath(os.path.expanduser(log))
    LOG_INSIDE = os.path.dirname(LOG) == ROOT
KINDS = ["routing", "reviewer-prior", "review-loop", "fix-design", "verification",
         "estimating", "scheduling", "harness", "release"]
ARTEFACTS = ["estimate-raw", "estimate-verified", "code", "schedule", "content", "other"]
STAGES = ["write", "check", "review", "verify", "fix", "integrate", "wait", "other"]
SECONDS_RE = re.compile(r"[0-9]+(?:\.[0-9])?", re.ASCII)  # the stored form: at most one decimal
TIMING_HEAD = "| Stage | Seconds | Note |\n|---|---|---|\n"
# Why a review round happened, one closed value per reviewer row. Order is the print order.
CAUSES = ("first_review", "fix_regression", "original_defect", "same_class", "old_debt",
          "reviewer_disagreement", "packet_error", "no_verdict_rerun", "final_approve", "other")
CAUSE_HELP = {
    "first_review": "round 1 of a commit that was never reviewed",
    "fix_regression": "the last fix made a new defect",
    "original_defect": "a real defect in the original work, found late",
    "same_class": "the same defect class at another place",
    "old_debt": "a defect that was there before this change",
    "reviewer_disagreement": "the reviewers disagreed",
    "packet_error": "the coordinator sent a wrong or incomplete packet",
    "no_verdict_rerun": "the last round gave no verdict",
    "final_approve": "nothing left to fix",
    "other": "none of the above",
}
# The causes that a better process could have prevented. One place: run-close, rounds and the
# docs all use it. A round is avoidable only when EVERY row of the round has one of these.
AVOIDABLE = ("fix_regression", "same_class", "packet_error", "no_verdict_rerun")
AVOIDABLE_RULE = ("a round is avoidable when every row in it has cause "
                  + ", ".join(AVOIDABLE[:-1]) + " or " + AVOIDABLE[-1])
UNRECORDED = "unrecorded"  # a round row with no cause: a hand row, or a note from before the column
VERDICTS = ("approve", "request_changes", "no_verdict")
ROUND_COLS = ("Round", "Reviewer", "Verdict", "Cause", "Findings", "Held", "Refuted",
              "Introduced / pre-existing", "Fix design given", "Note")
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
    text = open(path, encoding="utf-8-sig").read()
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
    def __enter__(self):
        if not ROOT:
            raise SystemExit("ledger not configured (internal error: call configure first)")
        os.makedirs(ROOT, exist_ok=True)
        self.f = open(os.path.join(ROOT, ".fo-lock"), "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        try:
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
    if not os.path.isdir(RUNS) or name not in os.listdir(RUNS):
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


def classify_row(header: list, cells: list, n: int) -> tuple:
    """(round key, cause) of one row, or (None, why) when the row is malformed.

    A row with a cause must have a valid cause and a round of 1 or more. A row with no cause is
    unrecorded; its round cell is read as well as it can be (an empty one is a round of its own).
    The reason never quotes the row: its text came from a person."""
    def cell(name, default_index=None):
        i = header.index(name) if name in header else default_index
        return cells[i] if i is not None and i < len(cells) else ""
    cause = cell("Cause")
    raw = cell("Round", 0)
    n_round = parse_round(raw)
    if cause:
        if cause not in CAUSES:
            return None, f"cause is not one of {list(CAUSES)}"
        if n_round is None:
            return None, "round is not a whole number of 1 or more"
        return n_round, cause
    if n_round is not None:
        return n_round, UNRECORDED
    return (raw.lower() if raw else ("row", n)), UNRECORDED


def run_rounds(body: str) -> tuple:
    """({round key: [cause of each row]}, number of malformed rows) of one run note."""
    header, rows = round_rows(body)
    rounds, malformed = {}, 0
    for n, cells in rows:
        key, cause = classify_row(header, cells, n)
        if key is None:
            malformed += 1
            continue
        rounds.setdefault(key, []).append(cause)
    return rounds, malformed


def round_summary(bodies: list, runs=None) -> dict:
    """Counts over the Rounds tables of the given note texts. runs, when given, names each text."""
    per_cause = {c: 0 for c in CAUSES + (UNRECORDED,)}
    out = {"run_notes": len(bodies), "rounds": 0, "rows": 0, "avoidable_rounds": 0, "avoidable_rows": 0,
           "unrecorded_rounds": 0, "malformed_rows": 0, "per_run": []}
    for i, body in enumerate(bodies):
        rounds, bad = run_rounds(body)
        out["malformed_rows"] += bad
        avoidable = 0
        for causes in rounds.values():
            for c in causes:
                per_cause[c] += 1
            out["rows"] += len(causes)
            out["avoidable_rows"] += sum(c in AVOIDABLE for c in causes)
            avoidable += all(c in AVOIDABLE for c in causes)  # the rule: every row of the round
            out["unrecorded_rounds"] += all(c == UNRECORDED for c in causes)
        out["rounds"] += len(rounds)
        out["avoidable_rounds"] += avoidable
        if runs is not None:
            out["per_run"].append({"run": runs[i], "rounds": len(rounds), "avoidable_rounds": avoidable})
    out["rows_per_cause"] = per_cause
    return out


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def share(part: int, whole: int) -> str:
    return f" ({round(100 * part / whole)}%)" if whole else ""


def cause_lines(s: dict) -> list:
    return [f"  {c:<22} {n}" for c, n in s["rows_per_cause"].items() if n]


def rounds_lines(s: dict) -> list:
    """The rounds part of the run-close output. [] when the note has no round row."""
    if not s["rows"] and not s["malformed_rows"]:
        return []
    out = [f"rounds: {s['rounds']} ({plural(s['rows'], 'row')})"] + cause_lines(s)
    if s["malformed_rows"]:
        out.append(f"  ({s['malformed_rows']} malformed round row(s) not counted; run lint)")
    out.append(f"avoidable rounds: {s['avoidable_rounds']} of {s['rounds']} ({AVOIDABLE_RULE})")
    out.append(f"avoidable rows: {s['avoidable_rows']} of {s['rows']}")
    if s["unrecorded_rounds"]:
        out.append(f"rounds with no recorded cause: {s['unrecorded_rounds']} (never counted as avoidable)")
    return out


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


def append_round_row(body: str, values: dict) -> str:
    """Add one row at the end of the Rounds table, each value under its own column name."""
    body = ensure_rounds_table(body)
    span, lines, first, end = rounds_block(body)
    header = split_cells(lines[first])
    lines.insert(end, "| " + " | ".join(values.get(h, "") for h in header) + " |")
    return body[:span[0]] + "\n".join(lines) + body[span[1]:]


def cmd_run_round(a):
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
    for k in ("findings", "held", "refuted"):
        raw = getattr(a, k)
        counts[k] = None if raw is None else parse_whole(raw, 0, 999999)
        if raw is not None and counts[k] is None:
            raise InputRefused(f"--{k} must be a whole number of 0 or more")
    if counts["findings"] is not None and (counts["held"] or 0) + (counts["refuted"] or 0) > counts["findings"]:
        raise InputRefused("--held plus --refuted is more than --findings")
    if a.cause == "final_approve" and a.verdict != "approve":
        raise InputRefused("--cause final_approve needs --verdict approve")
    values = {"Round": str(n), "Reviewer": reviewer, "Verdict": a.verdict, "Cause": a.cause,
              "Note": one_line(a.note).replace("|", "/")}
    for k, v in counts.items():
        values[k.capitalize()] = "" if v is None else str(v)
    with FolderLock():
        ensure_run(a.id)
        p = os.path.join(RUNS, f"fo-run-{a.id}.md")
        meta, body = read_note(p)
        body = append_round_row(body, values)
        meta["updated"] = today()
        atomic_write(p, render(meta, body))
        log_entry(f"frontier-orchestration run {a.id} round {n}",
                  [f"Run: {run_link(a.id)}", f"Reviewer: {reviewer}", f"Verdict: {a.verdict}", f"Cause: {a.cause}"])
    print(a.id, "round", n, a.verdict, a.cause)


DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)


def cmd_rounds(a):
    """Read only: no lock, no write, no log entry. A run counts by the date in its id (its start)."""
    since = None
    if a.since is not None:
        bad = "--since must be a date YYYY-MM-DD, for example 2026-11-13"
        if not DATE_RE.fullmatch(a.since):
            raise InputRefused(bad)
        try:
            since = dt.date.fromisoformat(a.since).isoformat()
        except ValueError:
            raise InputRefused(bad) from None
    names = sorted(f for f in os.listdir(RUNS) if f.startswith("fo-run-") and f.endswith(".md")) \
        if os.path.isdir(RUNS) else []
    bodies, runs, unreadable = [], [], 0
    for name in names:
        run = name[len("fo-run-"):-len(".md")]
        if since is not None and not (DATE_RE.fullmatch(run[:10]) and run[:10] >= since):
            continue
        try:
            with open(os.path.join(RUNS, name), encoding="utf-8-sig") as f:
                bodies.append(f.read())
        except (OSError, UnicodeDecodeError):
            unreadable += 1
            continue
        runs.append(run)
    s = round_summary(bodies, runs)
    top = sorted((r for r in s.pop("per_run") if r["rounds"]), key=lambda r: (-r["rounds"], r["run"]))[:5]
    if a.json:
        print(json.dumps({
            "since": since, "run_notes": s["run_notes"], "rounds": s["rounds"], "rows": s["rows"],
            "rows_per_cause": s["rows_per_cause"], "avoidable_causes": list(AVOIDABLE),
            "avoidable_rule": AVOIDABLE_RULE, "avoidable_rounds": s["avoidable_rounds"],
            "avoidable_rows": s["avoidable_rows"],
            "avoidable_round_share": round(s["avoidable_rounds"] / s["rounds"], 3) if s["rounds"] else None,
            "avoidable_row_share": round(s["avoidable_rows"] / s["rows"], 3) if s["rows"] else None,
            "unrecorded_rounds": s["unrecorded_rounds"], "malformed_rows": s["malformed_rows"],
            "unreadable_notes": unreadable, "top_runs": top}, indent=1))
        return
    where = f"since {since}" if since else "in all run notes"
    print(f"rounds {where}: {plural(s['run_notes'], 'run note')}, {plural(s['rounds'], 'round')}, "
          f"{plural(s['rows'], 'row')}")
    print("rows per cause:" + ("" if s["rows"] else " none"))
    for line in cause_lines(s):
        print(line)
    if s["malformed_rows"]:
        print(f"  ({s['malformed_rows']} malformed round row(s) not counted; run lint)")
    if unreadable:
        print(f"  ({unreadable} run note(s) could not be read)")
    print(f"avoidable rounds: {s['avoidable_rounds']} of {s['rounds']}{share(s['avoidable_rounds'], s['rounds'])}"
          f" ({AVOIDABLE_RULE})")
    print(f"avoidable rows: {s['avoidable_rows']} of {s['rows']}{share(s['avoidable_rows'], s['rows'])}")
    if s["unrecorded_rounds"]:
        print(f"rounds with no recorded cause: {s['unrecorded_rounds']} (never counted as avoidable)")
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
  with `fo.py lessons run-round` (one row per reviewer, with the cause of the round).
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

    A Rounds row with a cause must have a valid cause and round. Rows with no cause (old notes,
    hand rows) only get a hint: they stay valid and count as unrecorded."""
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
        header, rows = round_rows(body)
        unrecorded = 0
        for n, cells in rows:
            key, why = classify_row(header, cells, n)
            if key is None:
                print(f"{p}: round row (line {n} of the Rounds section) {why}"); problems += 1
            elif why == UNRECORDED:
                unrecorded += 1
        if unrecorded and "Cause" not in header:
            print(f"hint: {p}: {unrecorded} round row(s) and no Cause column; `rounds` counts them as "
                  f"{UNRECORDED}. Record new rounds with run-round: it adds the column.")
        elif unrecorded:
            print(f"hint: {p}: {unrecorded} round row(s) with no cause; `rounds` counts them as {UNRECORDED}.")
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
Each call adds one row to the Rounds table of the run note. run-close and `rounds` print
the rows per cause and the avoidable rounds.

Verdicts: """ + ", ".join(VERDICTS) + """

Causes (pick the main reason this round was needed or what it found):
""" + "\n".join(f"  {c:<22} {CAUSE_HELP[c]}" for c in CAUSES) + """

Avoidable causes: """ + ", ".join(AVOIDABLE) + """.
Rule: """ + AVOIDABLE_RULE + """.

Example (two reviewers, two rounds):
  fo.py lessons run-round 2026-11-20-demo-cache --round 1 --reviewer codex:gpt-6.1-sol \\
      --verdict request_changes --cause first_review --findings 3 --held 2 --refuted 1
  fo.py lessons run-round 2026-11-20-demo-cache --round 1 --reviewer gemini-3-pro \\
      --verdict approve --cause first_review --findings 0
  fo.py lessons run-round 2026-11-20-demo-cache --round 2 --reviewer codex:gpt-6.1-sol \\
      --verdict approve --cause final_approve""",
    "rounds": """count review rounds per cause over all run notes (read only)

Purpose: the week review. Prints the rows per cause, the avoidable rounds and the runs with
the most rounds. A run counts by the date in its id (the day it started). Rows with no
cause (old notes, hand rows) count as """ + UNRECORDED + """ and never as avoidable.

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
        ad.add_argument(f"--{k}", required=True)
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
    rr.add_argument("--note", default="", help="free text, folded to one line")
    subs["run-close"].add_argument("id")
    rd = subs["rounds"]; rd.add_argument("--since", help="only runs whose id date is this day or later (YYYY-MM-DD)")
    rd.add_argument("--json", action="store_true", help="print the counts as JSON")
    return ap, subs


def help_text(name: str) -> str:
    """The help of one subcommand. Builds a parser only: no ledger, file or network access."""
    return parser()[1][name].format_help().rstrip()


def main(argv=None, stats=None) -> int:
    """Run one lessons command. stats (for fo.py telemetry) gets "subcommand" only after the
    command line parsed, and the detail keys only after the work that they describe."""
    stats = {} if stats is None else stats
    ap, _ = parser()
    a = ap.parse_args(argv)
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
