"""route: ask Jev which model should do each task, then gate the answer on stakes.

Input (tasks.json):

    {
      "purpose": "one line on what the pipeline produces and who acts on it",
      "policy":  "Prefer the cheapest model that does the job reliably.",
      "tasks": {
        "<task_id>": {
          "what": "what this task does",
          "context_volume": "low | medium | high | very high",
          "output_kind": "prose | code | structured findings | pass/fail",
          "needs_independence": "no | YES - must fail differently from the producer",
          "verifiable_by_code": "no | partly | FULLY",
          "cost_sensitivity": "low | medium | high",
          "producer_vendor": "claude | codex | gemini (who made the artefact)",
          "needs_long_context": "no | yes",
          "candidates": ["model-id or alias", "..."]
        }
      }
    }

Why TWO questions per task: Choice confidence measures how concentrated the distribution is,
NOT whether the answer is right. Pruning obviously-wrong options makes confidence FALL while the
routing gets better. So a low-confidence route matters only when the task is also high-stakes.

Each decision also has two fields that say what to do next with the task:
  review  "tests" (low stakes and FULLY verifiable by code: the checks are the review), "one" (low
          stakes: one reviewer from a different vendor), "two" (stakes at or above the floor: two
          blind reviewers from different vendors). null on a REJECT.
  effort  "low" below the stakes floor, else "high". null on a REJECT.
"""

from __future__ import annotations

import math
import re

import fo_jev
import fo_policy

ACT_THRESHOLD = 0.80   # "act above roughly 0.8"
STAKES_FLOOR = 0.50    # below this, a routing tie is harmless
REVIEW_VENDORS = ("claude", "codex", "gemini")
# "yes", "no", "true", "false", "y", "n", optionally followed by a separator and a note
# ("YES - must fail differently"). Anything else ("not sure", "not optional") is rejected.
_YESNO = re.compile(r"^(yes|no|true|false|y|n)(?:\s*[-:,(\u2013\u2014].*)?$", re.S)
TIER_RANK = {"top": 4, "frontier": 3, "mid": 2, "small": 1, "judge": 0}
UNKNOWN_RANK = 5  # above every tier (the tier cap only)
STRICTNESS = ("act", "ESCALATE", "REJECT")  # a profile may make a decision stricter, never less strict


class RouteError(Exception):
    pass


class PartialRoute(RouteError):
    """Request 2 failed or left out a task while request 1 gave a REJECT. `decisions` holds every
    decision that was made (each REJECT of request 1 among them); `cause` is the failure of the
    other tasks, reported as a failed route is reported. fo.py exits 2 (a REJECT)."""

    def __init__(self, decisions: dict, cause: Exception):
        super().__init__(str(cause))
        self.decisions, self.cause = decisions, cause


class Roster:
    def __init__(self, data: dict):
        self.models = data.get("models", {})
        self.checked = data.get("checked", "")
        self.alias = {}
        self.exact = {}  # the full name that the vendor CLI takes (claude-...): resolve() reads it
        for mid, m in self.models.items():
            for a in m.get("aliases", []) or []:
                self.alias[a.lower()] = mid
            if isinstance(m.get("exact"), str):
                self.exact[m["exact"].lower()] = mid

    def canonical(self, candidate: str) -> str:
        c = str(candidate).strip()
        return self.alias.get(c.lower(), c)

    def resolve(self, candidate: str) -> str:
        """The roster id of a candidate or a judge pick: an alias or the exact id (the full name
        that the vendor CLI takes) finds its entry. Two spellings of one model are one id. Any
        other text stays as canonical() gives it. route() resolves every candidate with this
        before dedupe, tier lookup, tie detection and the tier cap."""
        c = self.canonical(candidate)
        return c if c in self.models else self.exact.get(c.lower(), c)

    def vendor_of(self, candidate: str) -> str:
        c = self.canonical(candidate)
        if c in self.models:
            return self.models[c].get("vendor", "")
        low = c.lower()
        if low.startswith(("gpt-", "codex")):
            return "codex"
        if low.startswith("gemini"):
            return "gemini"
        if low.startswith("claude"):
            return "claude"
        if low.startswith(("jev", "openjev")):
            return "jev"
        return ""

    def describe(self, candidate: str) -> str:
        m = self.models.get(self.canonical(candidate))
        return m["description"] if m else candidate

    def tier(self, candidate: str) -> int:
        m = self.models.get(self.canonical(candidate))
        return TIER_RANK.get((m or {}).get("tier", ""), 2)

    def entry(self, candidate: str) -> dict:
        """The roster entry of a model, or {} for a model that is not in the roster."""
        return self.models.get(self.canonical(candidate)) or {}

    def cap_tier(self, candidate: str) -> str:
        """The tier name for the tier cap. "unknown" when no entry or no known tier is found."""
        m = self.models.get(self.resolve(candidate)) or {}
        return m.get("tier") if m.get("tier") in TIER_RANK else "unknown"

    def cap_rank(self, candidate: str) -> int:
        """The tier rank for the tier cap. A model of unknown tier ranks above every tier, so a cap
        removes it (fail closed); the zero-candidate guard can still keep it."""
        return TIER_RANK.get(self.cap_tier(candidate), UNKNOWN_RANK)


def needs_independence(attrs: dict) -> bool:
    """YES / true -> True; no / false / missing -> False; anything else is an input error (fail closed)."""
    v = attrs.get("needs_independence")
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    s = str(v).strip().lower()
    if s == "":
        return False
    m = _YESNO.match(s)
    if not m:
        raise RouteError(f"needs_independence must be yes or no (optionally followed by ' - note'), not {v!r}")
    return m.group(1) in ("yes", "true", "y")


def independent_candidates(roster: Roster, tid: str, attrs: dict, enabled: set | None = None):
    """(allowed candidates, problems). Drops the producer's vendor, unknown vendors and disabled vendors."""
    # One id per model: two spellings (an alias, the exact id) are one candidate.
    cands = list(dict.fromkeys(roster.resolve(c) for c in (attrs.get("candidates") or list(roster.models))))
    problems = []
    if enabled is not None:
        kept = [c for c in cands if roster.vendor_of(c) in enabled or roster.vendor_of(c) == "jev"]
        problems += [f"{tid}: candidate {c} is from vendor {roster.vendor_of(c) or 'unknown'}, which is not enabled"
                     for c in cands if c not in kept]
        cands = kept
    if not needs_independence(attrs):
        if not cands:
            problems.append(f"{tid}: no candidate left")
        return cands, problems
    producer = str(attrs.get("producer_vendor") or "").strip().lower()
    if producer not in REVIEW_VENDORS:
        return [], problems + [f"{tid}: needs_independence YES but producer_vendor is {producer or 'missing'} "
                               f"(must be one of {', '.join(REVIEW_VENDORS)})"]
    # A reviewer must be a model that writes a review: Claude, Codex or Gemini, not the producer's
    # vendor. A judge (Jev) never counts as an independent reviewer.
    allowed = [c for c in cands if roster.vendor_of(c) in REVIEW_VENDORS and roster.vendor_of(c) != producer]
    for c in cands:
        if c in allowed:
            continue
        v = roster.vendor_of(c)
        problems.append(f"{tid}: candidate {c} is the producer's vendor {producer}" if v == producer else
                        f"{tid}: candidate {c} is a judge, not a reviewer (dropped)" if v == "jev" else
                        f"{tid}: candidate {c} has no known vendor (dropped; independence cannot be checked)")
    if not allowed:
        problems.append(f"{tid}: no candidate from a vendor other than {producer}")
    return allowed, problems


def probability(v, where: str) -> float:
    """A judge's number must be a finite probability. Anything else stops the route (fail closed)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0.0 <= v <= 1.0 or not math.isfinite(v):
        # Never echo the value: a judge reply is untrusted and may carry reflected secrets.
        raise RouteError(f"invalid judge reply: {where} is not a probability in [0, 1] "
                         f"(got a {type(v).__name__})")
    return float(v)


def gate(conf: float | None, stakes: float) -> tuple[str, str]:
    if conf is not None and conf >= ACT_THRESHOLD:
        return "act", f"confidence {conf:.2f} clears {ACT_THRESHOLD}"
    if stakes < STAKES_FLOOR:
        c = "no confidence (heuristic)" if conf is None else f"near-tie ({conf:.2f})"
        return "act", f"{c} but stakes {stakes:.2f} are low; the choice barely matters"
    c = "heuristic route" if conf is None else f"confidence {conf:.2f} below {ACT_THRESHOLD}"
    return "ESCALATE", f"{c} AND stakes {stakes:.2f} at or above {STAKES_FLOOR}"


# The review tier and the effort hint reuse STAKES_FLOOR. These thresholds are not measured: they
# only say that a task under the floor does not need the full two-reviewer ship gate.
REVIEW_TESTS, REVIEW_ONE, REVIEW_TWO = "tests", "one", "two"
EFFORT_LOW, EFFORT_HIGH = "low", "high"


def review_tier(stakes: float, attrs: dict) -> str:
    """How much review a task needs. `stakes` is the exact value the gate used."""
    if stakes >= STAKES_FLOOR:
        return REVIEW_TWO
    if str(attrs.get("verifiable_by_code", "")).strip().lower().startswith("fully"):
        return REVIEW_TESTS
    return REVIEW_ONE


def effort_hint(stakes: float, model_entry: dict | None) -> str:
    """The reasoning effort to ask for. The roster has no field that lists the effort levels of a
    model, so `model_entry` cannot clamp the hint today and the plain hint is returned."""
    return EFFORT_LOW if stakes < STAKES_FLOOR else EFFORT_HIGH


def next_step(stakes: float, attrs: dict, model_entry: dict | None) -> dict:
    return {"review": review_tier(stakes, attrs), "effort": effort_hint(stakes, model_entry)}


def heuristic_stakes(attrs: dict) -> float:
    s = 0.5
    if needs_independence(attrs):
        s += 0.25
    ver = str(attrs.get("verifiable_by_code", "")).lower()
    if ver.startswith("fully"):
        s -= 0.3
    elif ver.startswith("no"):
        s += 0.15
    if "high" in str(attrs.get("cost_sensitivity", "")).lower():
        s -= 0.1
    kind = str(attrs.get("output_kind", "")).lower()
    if "critique" in kind or "prose" in kind:
        s += 0.1
    return max(0.0, min(1.0, round(s, 2)))


def cap_task(roster: Roster, tid: str, cands: list, stakes: float, policy: dict, warn=None) -> tuple:
    """(capped candidates, the cap name or None, guard used). The profile's tier cap for these
    stakes, applied to candidates that already passed the independence filter."""
    cap = fo_policy.tier_cap(policy, stakes)
    if cap is None:
        return list(cands), None, False
    kept, removed, guard = fo_policy.cap_candidates(cands, roster.cap_rank, TIER_RANK[cap])
    for c in removed:
        if warn:
            warn(f"capped: {tid}: candidate {c} is tier {roster.cap_tier(c)}, above the cap {cap} "
                 f"of profile {policy['profile']}")
    return kept, cap, guard


def guard_note(cap: str, policy: dict) -> str:
    return (f"; tier cap {cap} of profile {policy['profile']} left no candidate, so the lowest-tier "
            "candidates were kept")


def no_relax(free_decision: str, capped: tuple) -> tuple:
    """(model, decision, why) of the capped choice, with its decision never less strict than the
    decision without the cap: a profile cannot turn an ESCALATE into act. The model and the why
    stay those of the capped choice (one answer set); only a note is added."""
    if STRICTNESS.index(free_decision) <= STRICTNESS.index(capped[1]):
        return capped
    return capped[0], free_decision, f"{capped[2]}; without the tier cap: {free_decision}; a profile never relaxes it"


def policy_fields(step: dict, stakes: float, cap, policy: dict) -> dict:
    """The capped effort and the policy keys of one decision (only when a policy is given)."""
    return {"effort": fo_policy.cap_effort(step["effort"], stakes, policy),
            "profile": policy["profile"], "tier_cap": cap,
            "reviewers": fo_policy.reviewers_for(step["review"], stakes, policy),
            "max_rounds": policy["max_rounds"], "fix_floor": policy["fix_floor"]}


def heuristic_pick(roster: Roster, cands: list, stakes: float) -> tuple:
    """(the best tier's candidates, decision, why) of the local rules."""
    if stakes >= STAKES_FLOOR:
        best = max(roster.tier(c) for c in cands)
    else:
        best = min(roster.tier(c) for c in cands if roster.tier(c) > 0) if any(roster.tier(c) > 0 for c in cands) else 0
    top = [c for c in cands if roster.tier(c) == best]
    decision, why = gate(None, stakes)
    if decision == "ESCALATE" and len(top) == 1:
        decision, why = "act", f"heuristic: one clear {('highest' if stakes >= STAKES_FLOOR else 'cheapest')} tier pick; stakes {stakes:.2f}"
    return top, decision, why


def heuristic_route(roster: Roster, tasks: dict, allowed: dict, policy: dict | None = None, warn=None) -> dict:
    out = {}
    for tid, attrs in tasks.items():
        stakes = heuristic_stakes(attrs)
        cands, cap, guard = allowed[tid], None, False
        if policy is not None:
            cands, cap, guard = cap_task(roster, tid, cands, stakes, policy, warn)
        top, decision, why = heuristic_pick(roster, cands, stakes)
        if len(cands) < len(allowed[tid]):  # the decision without the cap is the floor
            _, decision, why = no_relax(heuristic_pick(roster, allowed[tid], stakes)[1], (top[0], decision, why))
        if guard:
            why += guard_note(cap, policy)
        step = next_step(stakes, attrs, roster.entry(top[0]))
        out[tid] = {"model": top[0], "confidence": None, "stakes": stakes, "decision": decision,
                    "why": why, "judge": "heuristic", "tied_with": top[1:], **step}
        if policy is not None:
            out[tid].update(policy_fields(step, stakes, cap, policy))
    return out


def choice_question(roster: Roster, tid: str, attrs: dict, cands: list) -> dict:
    return {
        "type": "choice",
        "instructions": {"task_attributes": attrs,
                         "question": f"Given `task_attributes` and `models`, which model should perform `{tid}`? Apply `policy`."},
        "criteria": {c: roster.describe(c) for c in cands},
    }


def stakes_question(tid: str, attrs: dict) -> dict:
    return {
        "type": "noul",
        "instructions": {"task_attributes": attrs,
                         "question": f"Would a mistake on `{tid}` be EXPENSIVE or HARD TO DETECT, such that it justifies a frontier-tier model rather than a mid-tier one?"},
        "criteria": {"true": "An error propagates into a decision someone acts on, or is hard to catch downstream.",
                     "false": "An error is cheap, obvious, or caught by a later mechanical check."},
    }


def build_questions(roster: Roster, tasks: dict, allowed: dict) -> dict:
    questions = {}
    for tid, attrs in tasks.items():
        questions[f"route_{tid}"] = choice_question(roster, tid, attrs, allowed[tid])
        questions[f"stakes_{tid}"] = stakes_question(tid, attrs)
    return questions


def ask_answers(jev_settings: dict, state: dict, questions: dict) -> dict:
    answers = fo_jev.ask(jev_settings, state, questions)["answers"]
    if not isinstance(answers, dict):
        raise RouteError("invalid judge reply: 'answers' is not an object")
    return answers


def route(spec: dict, roster: Roster, jev_settings: dict, enabled: set | None = None,
          warn=None, policy: dict | None = None) -> dict:
    """The decisions per task. With `policy` (fo_policy.resolve), the profile caps the model tier
    after the independence filter and caps the effort, and each decision gains the keys profile,
    tier_cap, reviewers, max_rounds and fix_floor. Without it, the result is the same as before
    profiles existed. No profile relaxes the independence rule, REJECT or ESCALATE."""
    tasks = spec.get("tasks") or {}
    if not tasks:
        raise RouteError("spec has no tasks")
    allowed = {}
    for tid, attrs in tasks.items():
        cands, problems = independent_candidates(roster, tid, attrs, enabled)
        if not cands:
            kind = "independence rule" if needs_independence(attrs) else "no usable candidate"
            raise RouteError(f"{kind}: " + "; ".join(problems))
        for p in problems:
            if warn:
                warn(f"dropped: {p}")
        allowed[tid] = cands
    if jev_settings.get("backend") == "off":
        return heuristic_route(roster, tasks, allowed, policy, warn)

    state = {"purpose": spec.get("purpose", ""),
             "policy": spec.get("policy", "Prefer the cheapest model that does the job reliably."),
             "models": {c: roster.describe(c) for cs in allowed.values() for c in cs},
             "tasks": tasks}
    # Request 1 is the request of today: stakes and choice over every allowed candidate. Its
    # decision is the floor: a profile may only make it stricter (no_relax).
    answers = ask_answers(jev_settings, state, build_questions(roster, tasks, allowed))
    first, capped = {}, {}
    for tid in tasks:
        choice, noul = answers.get(f"route_{tid}"), answers.get(f"stakes_{tid}")
        if not isinstance(choice, dict) or not isinstance(noul, dict):
            raise RouteError(f"invalid judge reply: missing or malformed answers for task {tid}")
        stakes = probability(noul.get("noul"), f"stakes_{tid}.noul")
        conf = probability(choice.get("confidence"), f"route_{tid}.confidence")
        first[tid] = (stakes, conf, judged(roster, choice, conf, stakes, allowed[tid], allowed[tid], policy))
        capped[tid] = (cap_task(roster, tid, allowed[tid], stakes, policy, warn) if policy is not None
                       else (allowed[tid], None, False))
    # Request 2 only for the tasks where the cap removed a candidate at these stakes and request 1
    # did not REJECT (a REJECT stays the result: no second request can undo it): the choice again,
    # over the capped candidates only.
    need = [tid for tid in tasks if len(capped[tid][0]) < len(allowed[tid]) and first[tid][2][1] != "REJECT"]
    second, failed = {}, None
    if need:
        state2 = dict(state, models={c: roster.describe(c) for tid in need for c in capped[tid][0]})
        try:
            second = ask_answers(jev_settings, state2, {f"route_{tid}": choice_question(roster, tid, tasks[tid],
                                                                                        capped[tid][0]) for tid in need})
        except (fo_jev.JevError, RouteError) as e:  # a first-request REJECT stays the result (below)
            failed = e
    out = {}
    for tid in tasks:
        stakes, conf, (pick, decision, why) = first[tid]
        cands, cap, guard = capped[tid]
        if policy is not None and cap is None:
            cap = fo_policy.tier_cap(policy, stakes)  # a cap that binds no candidate is still reported
        if tid in need:
            try:  # a task that request 2 failed or left out gets no decision
                choice = second.get(f"route_{tid}") if failed is None else None
                if not isinstance(choice, dict):
                    raise failed or RouteError(f"invalid judge reply: missing or malformed answers for task {tid}")
                conf = probability(choice.get("confidence"), f"route_{tid}.confidence")
            except (fo_jev.JevError, RouteError) as e:
                failed = e
                continue
            pick, decision, why = no_relax(decision, judged(roster, choice, conf, stakes, cands, allowed[tid], policy))
        if guard:
            why += guard_note(cap, policy)
        # A REJECT has no usable pick, so there is no next step for it.
        step = ({"review": None, "effort": None} if decision == "REJECT"
                else next_step(stakes, tasks[tid], roster.entry(pick)))
        out[tid] = {"model": pick, "confidence": round(conf, 3), "stakes": round(stakes, 3),
                    "stakes_exact": stakes,  # the unrounded value the gate used (for scoring)
                    "decision": decision, "why": why, "judge": jev_settings.get("model") or "jev", **step}
        if policy is not None:
            out[tid].update(policy_fields(step, stakes, cap, policy))
    if failed is not None:  # without a REJECT, the base result of a failed route: no decision
        if any(d["decision"] == "REJECT" for d in out.values()):
            raise PartialRoute(out, failed)
        raise failed
    return out


def judged(roster: Roster, choice: dict, conf: float, stakes: float, cands: list, allowed: list, policy) -> tuple:
    """(model, decision, why) of one judge choice over `cands`. A pick outside `cands` is a REJECT."""
    raw = choice.get("choice")
    pick = roster.resolve(raw) if isinstance(raw, str) else ""
    if pick in cands:
        return (pick,) + gate(conf, stakes)
    # Show the pick only when it is a roster id: any other text came from the server.
    shown = pick if pick in roster.models else "(not a roster id)"
    why = f"the judge picked {shown}, which is not an allowed candidate"
    if pick in allowed and len(cands) < len(allowed):
        why += f" (the tier cap of profile {policy['profile']} removed it)"
    return shown, "REJECT", why


def self_check(spec: dict, roster: Roster) -> list:
    """No-network check of the roster and a spec. Returns a list of problems."""
    problems = [f"roster id without a vendor: {m}" for m, e in roster.models.items() if not e.get("vendor")]
    problems += [f"roster id without a description: {m}" for m, e in roster.models.items() if not e.get("description")]
    seen = {}
    for mid, e in roster.models.items():
        for a in e.get("aliases", []) or []:
            if a.lower() in seen and seen[a.lower()] != mid:
                problems.append(f"alias {a} names both {seen[a.lower()]} and {mid}")
            seen[a.lower()] = mid
    for tid, attrs in (spec.get("tasks") or {}).items():
        for c in attrs.get("candidates") or []:
            if roster.canonical(c) not in roster.models:
                problems.append(f"{tid}: candidate {c} is not in the roster")
        try:
            problems += independent_candidates(roster, tid, attrs)[1]
        except RouteError as e:
            problems.append(f"{tid}: {e}")
    return problems


def render(decisions: dict) -> str:
    width = max(len(t) for t in decisions)
    lines = [f"{'task'.ljust(width)}  {'model':18} {'conf':>5} {'stakes':>7}  decision",
             "-" * (width + 46)]
    for tid, d in decisions.items():
        conf = "  -  " if d["confidence"] is None else f"{d['confidence']:>5.2f}"
        lines.append(f"{tid.ljust(width)}  {d['model']:18} {conf} {d['stakes']:>7.2f}  {d['decision']}")
    lines.append("")
    for tid, d in decisions.items():
        tie = f" (tied with {', '.join(d['tied_with'])})" if d.get("tied_with") else ""
        lines.append(f"  {tid}: {d['why']}{tie}")
    if any(d.get("judge") == "heuristic" for d in decisions.values()):
        lines.append("\nJudge: local heuristic (jev.backend = off). No calibrated confidence; stakes are rule-based.")
    esc = [t for t, d in decisions.items() if d["decision"] == "ESCALATE"]
    rej = [t for t, d in decisions.items() if d["decision"] == "REJECT"]
    if esc:
        lines.append(f"\nESCALATED: {', '.join(esc)}")
        lines.append("Break the tie with HEAD-TO-HEAD Nouls over the same candidates, or run both and reconcile.")
    if rej:
        lines.append(f"\nREJECTED (pick is not an allowed candidate): {', '.join(rej)}")
    lines.append("\nnext step per task:")
    for tid, d in decisions.items():
        lines.append(f"  {tid}: review {d.get('review') or '-'}, effort {d.get('effort') or '-'}")
    return "\n".join(lines)


DEMO = {
    "purpose": "A pipeline producing a defensible engineering estimate a customer will budget against.",
    "policy": "Prefer the cheapest model that does the job reliably. Spend frontier capability only where a mistake is expensive or hard to detect.",
    "tasks": {
        "repo_sweep": {"what": "Read repositories and report, with file:line citations, what the code does today.",
                       "context_volume": "very high", "output_kind": "structured findings",
                       "needs_independence": "no", "verifiable_by_code": "partly: citations can be checked",
                       "cost_sensitivity": "high, many parallel lanes",
                       "candidates": ["opus", "fable", "sonnet"]},
        "estimate_review": {"what": "Attack a finished estimate: find the underestimated item and the unpriced dependency.",
                            "context_volume": "medium", "output_kind": "argued critique",
                            "needs_independence": "YES - must fail differently from the producer",
                            "verifiable_by_code": "partly", "cost_sensitivity": "low, one call",
                            "producer_vendor": "claude", "needs_long_context": "no",
                            "candidates": ["gpt-6-astra", "gpt-6.1-sol", "gpt-5.6-sol", "gemini-4-argon"]},
        "arithmetic_audit": {"what": "Check the numbers add up and nothing is double counted.",
                             "context_volume": "low", "output_kind": "pass/fail",
                             "needs_independence": "no", "verifiable_by_code": "FULLY",
                             "cost_sensitivity": "high",
                             "candidates": ["haiku", "sonnet", "jev"]},
    },
}
