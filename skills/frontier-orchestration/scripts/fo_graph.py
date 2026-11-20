"""graph: an optional task graph on top of tasks.json, checked offline, planned into waves.

Optional fields per task (a task with none of them behaves exactly as before):

    "kind":       "produce | validate | review | integrate"
    "depends_on": ["<task_id>", ...]   tasks that must finish first
    "writes":     ["src/a/**", ...]    repo-relative path globs this task may change
    "verify":     "make test"          the command that proves the task is done (only printed)
    "heavy":      true                 the task boots a simulator or runs a cold build

Why: two tasks can run at the same time only when neither needs the other and they change
different files. `check` finds the specs where that is not true. `waves` groups the tasks into
levels that a host agent can run one level at a time. This module runs nothing: it never
evaluates or executes a field value, it never calls the network, and it measures no speed gain.
"""

from __future__ import annotations

import fnmatch
import re

KINDS = ("produce", "validate", "review", "integrate")
FIELDS = ("kind", "depends_on", "writes", "verify", "heavy")
_WILD_START = "*?["
_WILD_ANY = "*?[]"
_DRIVE = re.compile(r"^[A-Za-z]:")


class GraphError(Exception):
    pass


def _safe(value, limit: int = 120) -> str:
    """Field values come from a file the user wrote: show them without control characters."""
    s = "".join(c if c.isprintable() else "?" for c in str(value))
    return s if len(s) <= limit else s[:limit - 3] + "..."


def _tasks(spec: dict) -> dict:
    tasks = spec.get("tasks") if isinstance(spec, dict) else None
    return tasks if isinstance(tasks, dict) else {}


# ---------- write scopes ----------

def _bad_write(entry) -> str:
    """Why a writes entry is refused, or "" when it is a usable relative path or glob."""
    if not isinstance(entry, str) or not entry.strip():
        return "is empty"
    e = entry.strip()
    if e.startswith(("/", "\\", "~")) or _DRIVE.match(e):
        return "is absolute; use a path relative to the repository"
    if ".." in re.split(r"[/\\]", e):
        return "contains '..'"
    return ""


def _norm(entry: str) -> str:
    # Lower case on purpose: a case-insensitive file system (the macOS default) makes "Src/a" and
    # "src/a" one file, and an overlap check must not miss that.
    e = re.sub(r"/+", "/", entry.strip().replace("\\", "/")).lower()
    while e.startswith("./"):
        e = e[2:]
    e = e.rstrip("/")
    return "**" if e in ("", ".") else e


def _patterns(entry: str) -> list:
    """The fnmatch patterns an entry stands for. A plain path may be a folder, so it also
    covers everything under it. A glob covers what fnmatch matches (its * crosses "/")."""
    e = _norm(entry)
    return [e] if any(c in e for c in _WILD_START) else [e, e + "/*"]


def _may_meet(p: str, q: str) -> bool:
    """True when one path could match both patterns. When unsure, True (the safe answer)."""
    pw = any(c in p for c in _WILD_START)
    qw = any(c in q for c in _WILD_START)
    if not pw and not qw:
        return p == q
    if fnmatch.fnmatchcase(p, q) or fnmatch.fnmatchcase(q, p):
        return True
    if not pw or not qw:
        return False  # a plain path meets a glob only when the glob matches it
    # Two globs: any common match starts with both literal heads and ends with both literal tails.
    # That is necessary, not sufficient, so a pass here is reported as an overlap.
    ph, qh = p[:min(p.find(c) for c in _WILD_START if c in p)], q[:min(q.find(c) for c in _WILD_START if c in q)]
    pt, qt = p[max(p.rfind(c) for c in _WILD_ANY) + 1:], q[max(q.rfind(c) for c in _WILD_ANY) + 1:]
    return (ph.startswith(qh) or qh.startswith(ph)) and (pt.endswith(qt) or qt.endswith(pt))


def overlaps(a: str, b: str) -> bool:
    """True when two writes entries could name the same file."""
    return any(_may_meet(p, q) for p in _patterns(a) for q in _patterns(b))


# ---------- graph helpers ----------

def _deps(attrs: dict, ids) -> list:
    d = attrs.get("depends_on")
    if not isinstance(d, list):
        return []
    return [x for x in d if isinstance(x, str) and x in ids]


def _edges(tasks: dict) -> dict:
    """task id -> the known task ids it depends on (self edges removed; check reports them)."""
    ids = set(tasks)
    return {t: [d for d in _deps(a, ids) if d != t] if isinstance(a, dict) else [] for t, a in tasks.items()}


def _ancestors(edges: dict) -> dict:
    """task id -> every task it depends on, directly or through other tasks."""
    out = {}
    for t in edges:
        seen, todo = set(), list(edges[t])
        while todo:
            d = todo.pop()
            if d not in seen:
                seen.add(d)
                todo.extend(edges.get(d, []))
        out[t] = seen
    return out


def _cycles(edges: dict, anc: dict) -> list:
    """Each cycle as its task ids in file order. Two ids share a cycle when each reaches the other."""
    out, placed = [], set()
    for t in edges:
        if t in placed or t not in anc[t]:
            continue
        group = [u for u in edges if u == t or (u in anc[t] and t in anc[u])]
        placed.update(group)
        out.append(group)
    return out


# ---------- check ----------

def _field_problems(tid: str, attrs: dict, ids) -> list:
    name, p = _safe(tid), []
    kind = attrs.get("kind")
    if kind is not None:
        if not isinstance(kind, str):
            p.append(f"{name}: kind must be a string")
        elif kind not in KINDS:
            p.append(f"{name}: kind '{_safe(kind, 40)}' is not one of {', '.join(KINDS)}")
    deps = attrs.get("depends_on")
    if deps is not None:
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            p.append(f"{name}: depends_on must be a list of task ids")
        else:
            for d in deps:
                if d == tid:
                    p.append(f"{name}: the task depends on itself")
                elif d not in ids:
                    p.append(f"{name}: depends_on names '{_safe(d, 60)}', which is not a task")
    writes = attrs.get("writes")
    if writes is not None:
        if not isinstance(writes, list):
            p.append(f"{name}: writes must be a list of paths")
        else:
            for e in writes:
                why = _bad_write(e)
                if why:
                    shown = f" '{_safe(e, 60)}'" if isinstance(e, str) and e.strip() else ""
                    p.append(f"{name}: writes entry{shown} {why}")
    verify = attrs.get("verify")
    if verify is not None and (not isinstance(verify, str) or not verify.strip()):
        p.append(f"{name}: verify must be a non-empty string")
    heavy = attrs.get("heavy")
    if heavy is not None and not isinstance(heavy, bool):
        p.append(f"{name}: heavy must be true or false")
    return p


def _good_writes(attrs: dict) -> list:
    w = attrs.get("writes")
    return [e for e in w if not _bad_write(e)] if isinstance(w, list) else []


def _check(spec: dict) -> list:
    """Every problem as (kind, text). The kind is a closed name for telemetry; the text is for people."""
    tasks = _tasks(spec)
    ids = set(tasks)
    problems = []
    for tid, attrs in tasks.items():
        if not isinstance(attrs, dict):
            problems.append(("field", f"{_safe(tid)}: the task must be an object"))
            continue
        problems += [("field", p) for p in _field_problems(tid, attrs, ids)]
    tasks = {t: a for t, a in tasks.items() if isinstance(a, dict)}
    edges = _edges(tasks)
    anc = _ancestors(edges)
    for group in _cycles(edges, anc):
        problems.append(("cycle", "depends_on has a cycle: " + ", ".join(_safe(t) for t in group)))
    order = list(tasks)
    for i, a in enumerate(order):
        for b in order[i + 1:]:
            if a in anc[b] or b in anc[a]:
                continue  # ordered tasks never run at the same time
            hit = next(((x, y) for x in _good_writes(tasks[a]) for y in _good_writes(tasks[b]) if overlaps(x, y)), None)
            if hit:
                problems.append(("write_overlap",
                                 f"{_safe(a)} and {_safe(b)}: writes overlap ('{_safe(hit[0], 60)}' and "
                                 f"'{_safe(hit[1], 60)}') and neither task depends on the other; "
                                 "add depends_on or split the paths"))
    for tid, attrs in tasks.items():
        kind = attrs.get("kind")
        verify = attrs.get("verify")
        if kind == "produce" and _good_writes(attrs) and not (isinstance(verify, str) and verify.strip()):
            problems.append(("verify_missing", f"{_safe(tid)}: a produce task with writes needs a verify command"))
        if kind == "review" and not attrs.get("depends_on"):
            problems.append(("review_no_deps", f"{_safe(tid)}: a review task needs depends_on (the work it reviews)"))
    producers = [t for t, a in tasks.items() if a.get("kind") == "produce" and _good_writes(a)]
    if len(producers) >= 2:
        merged = any(a.get("kind") == "integrate" and set(producers) <= anc[t] for t, a in tasks.items())
        if not merged:
            problems.append(("integrate_missing",
                             f"produce tasks {', '.join(_safe(t) for t in producers)} write files, but no "
                             "integrate task depends on all of them: add one integrate task, so the merged "
                             "result is tested and reviewed once"))
    return problems


def check(spec: dict) -> list:
    """No-network check of the graph fields. Returns a list of problems ([] for a spec without them)."""
    return [text for _, text in _check(spec)]


def kinds(spec: dict) -> list:
    """The distinct problem kinds of check(), sorted. [] when the graph has no problem."""
    return sorted({kind for kind, _ in _check(spec)})


def task_count(spec) -> int:
    """The number of tasks. Never raises: a spec or tasks that is not an object has 0."""
    return len(_tasks(spec))


# ---------- plan ----------

def waves(spec: dict) -> list:
    """Topological levels in file order. At most one heavy task per wave: later ones wait.
    Raises GraphError on a cycle or a depends_on that is not a list of task ids."""
    tasks = _tasks(spec)
    for tid, attrs in tasks.items():
        deps = attrs.get("depends_on") if isinstance(attrs, dict) else None
        if deps is not None and (not isinstance(deps, list)
                                 or not all(isinstance(d, str) and d in tasks for d in deps)):
            raise GraphError(f"{_safe(tid)}: depends_on must be a list of task ids")
        if isinstance(deps, list) and tid in deps:
            raise GraphError(f"depends_on has a cycle: {_safe(tid)}")
    edges = _edges(tasks)
    done, left, out = set(), list(tasks), []
    while left:
        ready = [t for t in left if all(d in done for d in edges[t])]
        if not ready:
            anc = _ancestors({t: edges[t] for t in left})
            ids = [t for g in _cycles({t: edges[t] for t in left}, anc) for t in g] or left
            raise GraphError("depends_on has a cycle: " + ", ".join(_safe(t) for t in ids))
        wave, heavy_seen = [], False
        for t in ready:
            attrs = tasks[t] if isinstance(tasks[t], dict) else {}
            if attrs.get("heavy") is True:
                if heavy_seen:
                    continue  # one heavy lane per wave: a second one waits for the next wave
                heavy_seen = True
            wave.append(t)
        out.append(wave)
        done.update(wave)
        left = [t for t in left if t not in done]
    return out


def summary(spec: dict) -> dict:
    """Task count, wave count, longest dependency chain (in tasks) and the largest wave size."""
    w = waves(spec)
    edges = _edges(_tasks(spec))
    depth = {}
    for t in (t for wave in w for t in wave):  # waves are in dependency order
        depth[t] = 1 + max((depth[d] for d in edges[t]), default=0)
    return {"tasks": len(edges), "waves": len(w), "longest_chain": max(depth.values(), default=0),
            "widest_wave": max((len(x) for x in w), default=0)}


def plan_tasks(spec: dict) -> dict:
    """The graph fields of each task, with defaults, for printing."""
    out = {}
    for tid, attrs in _tasks(spec).items():
        a = attrs if isinstance(attrs, dict) else {}
        out[tid] = {"kind": a.get("kind"), "depends_on": list(a.get("depends_on") or []),
                    "writes": list(a.get("writes") or []), "verify": a.get("verify"),
                    "heavy": a.get("heavy") is True}
    return out


def render(spec: dict) -> str:
    w, s, info = waves(spec), summary(spec), plan_tasks(spec)
    lines = []
    for n, wave in enumerate(w, 1):
        lines.append(f"wave {n}")
        for t in wave:
            i = info[t]
            heavy = " (heavy)" if i["heavy"] else ""
            lines.append(f"  {_safe(t)}  kind {_safe(i['kind'] or '-', 20)}{heavy}")
            lines.append(f"    writes: {', '.join(_safe(e, 80) for e in i['writes']) or '-'}")
            lines.append(f"    verify: {_safe(i['verify'], 200) if i['verify'] else '-'}")
            lines.append(f"    depends on: {', '.join(_safe(d) for d in i['depends_on']) or '-'}")
    lines.append(f"tasks {s['tasks']}, waves {s['waves']}, longest chain {s['longest_chain']}, "
                 f"widest wave {s['widest_wave']}")
    lines.append("These waves are a plan for the host agent. This tool runs nothing and measures no speed gain.")
    return "\n".join(lines)
