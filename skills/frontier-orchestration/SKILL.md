---
name: frontier-orchestration
description: >-
  Routes high-stakes work across frontier models (Claude, Codex/GPT, Gemini) instead of doing everything on one, with a System One judge (TypeSafe Jev or open OpenJev) picking the model. Use when a task is expensive to get wrong or spans many files: engineering estimates, architecture rulings, audits, adversarial or cross-vendor review, ship gates, or any answer someone will act on. Covers discovering which models are reachable today, asking Jev to route, why routing confidence is not correctness, the confidence x stakes gate, the different-vendor review rule, and the learning loop (recall lessons before a run, retro and record after). Triggers - "which model should", "route this", "second opinion", "adversarial review", "cross-vendor", "model selection", "orchestrate", "estimate", "is this worth a frontier model", "ship gate", "lessons learned", "retro", "jev", "openjev".
---

# Frontier orchestration

One model doing everything is the expensive failure mode. No model is weak; **a model cannot
see its own blind spot**, and the work that matters most is exactly where that blind spot costs.

This skill is the routing layer: discover what is reachable, let Jev pick, gate the pick on
stakes, and spend cross-vendor capability only where it pays.

All commands below run one stdlib-only script. `${CLAUDE_SKILL_DIR}` is the folder that holds
this SKILL.md (Claude Code fills it in; on other hosts use that folder's absolute path):

```
python3 -I "${CLAUDE_SKILL_DIR}/scripts/fo.py" <command>
```

Below, `fo.py` means that full command.

---

## 0. First use on a machine: setup

A person sets up with the interactive installer: `fo.py install` (decision engine, providers,
telemetry). An agent cannot drive that terminal UI: run `fo.py doctor`, and if the config is not
written yet, run `fo.py setup --non-interactive`.
When setup exits 3 it prints questions: ask the user each one, with its options (in Claude Code,
use AskUserQuestion), then run setup again with the answers as flags. **Never answer for the
user, above all the telemetry question.** If setup prints `API key ... NOT FOUND`, show the user
the exact command it printed; the user runs it. Never ask for a key in chat.

What setup decides (all stored in `~/.config/frontier-orchestration/config.json`, never a key):

| Setting | Options |
|---|---|
| Jev backend (`--jev`) | `typesafe` (hosted Jev, `TYPESAFE_API_KEY`), `openjev` (self-hosted OpenJev, no key), `codiv` (hosted OpenJev, `CODIV_API_KEY`), `custom` (`--jev-url`), `off` (local rule-based router) |
| Providers (`--providers`) | any of `claude,codex,gemini`; each reached by the first transport found (§1a) |
| Telemetry (`--telemetry`) | `yes` or `no`. Opt-in, anonymous counts only (see `references/privacy.md`) |
| Ledger (`--ledger`) | a folder for lessons and runs; default `~/.local/share/frontier-orchestration/ledger` |
| Profile (`--profile`, `--max-rounds`, `--fix-floor`) | `cheap`, `fast`, `frontier` (default); see `fo.py policy`. Optional. After the required answers, offer one optional question for the profile (one line per option, default `frontier`); pass `--profile` only when the user picks one. `--max-rounds` and `--fix-floor` stay flags only. In Claude Code, the /plugin options (profile, round cap, fix floor) win over the config from the next session; `fo.py policy` shows the source `plugin option` |

Then `fo.py doctor --live` makes one tiny Jev call and checks every provider transport.

---

## 1. Never hardcode a model. Discover, then use aliases.

Model names go stale fast. Three rules keep "always the latest" true without edits.

**Refresh first; it costs nothing.** `fo.py refresh` returns at once with the last snapshot: CLI
versions, the models each CLI offers today, and a DRIFT list against the roster. When the
snapshot is older than 24 h it starts one detached worker and still returns at once; the next
call shows new data. `--wait` refreshes in the foreground. CLI self-updates are opt-in
(`refresh.upgrade_clis`). A model a CLI offers that your transport does not admit is not
reachable: tell the user and use a listed model.

**Claude side: address by ALIAS.** In Claude Code the Agent tool takes `fable`, `opus`, `sonnet`,
`haiku`, which resolve to the current model of that tier. Writing an exact id into a script
pins you to a model that will be superseded. The dated map of exact ids lives in
`data/roster.json`; override it in `~/.config/frontier-orchestration/roster.json`.

**Other vendors: check before you rely on a model.** Use an id that `fo.py refresh` shows as
offered today. If a call fails, read the error first:

- "unknown model", "not supported", 404: not reachable today. Check the spelling, then use a
  listed id.
- 401 or 403: a sign-in or key problem. It is not transient; tell the user.
- 429 or quota: wait for the window or use a smaller tier. Do not loop retries.

Fall back to the previous tier and **say so in the output**. Never present a result as coming
from a model you did not actually reach. A review with no result has no verdict: never count it
as approve or block; re-run it.

## 1a. How each vendor is reached

`fo.py providers` prints, for this host, how each provider is reached and whether its CLI is
signed in. The skill uses each vendor's own CLI in read-only mode through one command, with no
bridge or daemon:

```
fo.py ask codex --prompt-file packet.md --cwd <repo>     # codex exec --sandbox read-only
fo.py ask gemini --prompt-file packet.md --cwd <repo>    # agy --print --mode plan
fo.py ask claude --prompt-file packet.md                 # from a Codex or agy host
```

The answer goes to a file; the status is `ok`, `failed`, `timeout` or `empty`, and only `ok` is a
verdict. In Claude Code, reach Claude with the Agent tool. Run long reviews in the background and
read the out file when they end. Details, flags and failure signs: `references/providers.md`.

- A job on your own vendor is not independent. It never counts as the different-vendor review.
- Reviewers are always read-only. They advise; the driving session owns acceptance.
- Before a workflow depends on a cross-vendor model, send one tiny ask per provider ("Reply
  with one line: your model name") and read the answer. A dead lane found late wastes a round.

---

## 2. What each tier is actually for

Capability is not the only axis. Cost and **independence** matter as much.

| Tier | Spend it on |
|---|---|
| Claude top (`fable`) | The hardest reasoning, difficult code, long-horizon agentic work. Highest price |
| Claude frontier (`opus`) | Orchestration, holding a whole codebase, long prose that must stay accurate. The default |
| Claude mid (`sonnet`) | Well-specified bulk work: repo sweeps, mechanical edits, an exact recipe |
| Claude small (`haiku`) | Trivial mechanical steps where an error is obvious and cheap |
| Codex frontier (`sol`, `astra`; the newest, `gpt-6.3-astra`, by full id) | **Adversarial review and root-cause reasoning, because it is a different vendor and fails differently** |
| Codex small (`luna`) | Cheap bounded checks |
| Gemini frontier (`gemini-4-neon`, `gemini-4-carbon`) | A third blind review lane. `argon` points at `gemini-4-argon`, which Google retired on 2026-12-15: name a Gemini 4 id in full |
| Gemini fast (`flash` through Gemini CLI; through agy, `hydrogen` is the fast Gemini 4, roster tier frontier) | Cheap bounded checks and long-context skims |
| Jev / OpenJev | Typed judgments and calibrated probabilities that *code* acts on. No text, no reasoning |

**The load-bearing property of the Codex tier is not that it is smarter. It is that it is not
Claude.** Gemini is a third vendor, so it fails differently from both.

---

## 3. Ask Jev which model, not yourself

`fo.py route tasks.json` asks Jev two questions per task with `frontier`, and up to four in the
same request when a `cheap` or `fast` tier cap can bind; then it applies the gate (§5). `--demo`
runs a worked example; `--check` validates a spec with no network; `--json` gives code-readable
output. Exit code 1 means the route failed and gave no decision (for example, the independence
rule left no candidate). Exit code 2 means a REJECT decision: the judge picked a model that is
not an allowed candidate. Each decision also has a `review` tier and an `effort` level (§9);
both are null on a REJECT.

Give Jev **structured task attributes**, not prose: `context_volume`, `output_kind`,
`needs_independence`, `verifiable_by_code`, `cost_sensitivity`, `producer_vendor` (who made the
artefact), `needs_long_context`. With `needs_independence: YES`, the router needs
`producer_vendor`, drops that vendor's candidates before asking, drops candidates of unknown
vendor (fail closed), and rejects a same-vendor pick.

Criteria shapes, if you write your own System One calls: Choice takes a **map** option -> rubric;
Noul takes `{"true": ..., "false": ...}`; Score takes an **ordered array** of levels.

With `jev.backend = off` the router uses local rules: no calibrated confidence, rule-based
stakes. It still enforces independence and still escalates high-stakes ties. Say so when you
report a route.

Before you trust a new engine or model id, run `fo.py eval` (sanity and routing suites; exit 0
pass, 1 fail, 2 error) and report its accuracy.

---

## 4. Confidence is not correctness

**Choice confidence measures how concentrated the probability distribution is. It does not
measure whether the answer is right.**

Measured on five routing tasks: pruning the obviously-wrong options made mean confidence
**fall** (0.770 -> 0.740) while the routing got *better*. The wrong options had padded the
winner's margin. Two routes collapsed to near-ties because every surviving candidate was
defensible.

**So do not tune prompts to raise the confidence number.** A near-tie between two good options
is information: it says the choice barely matters.

---

## 5. The gate: confidence x stakes

Two questions per task: a **Choice** (which model; gives `confidence`) and a **Noul** (would a
mistake be expensive or hard to detect; gives `stakes`). With `cheap` or `fast`, the same request
can ask up to four per task: one more Choice over each capped set. Then:

```
if confidence >= 0.80   -> act on the choice
elif stakes < 0.50      -> act anyway; a tie here is harmless
else                    -> ESCALATE: head-to-head Nouls, or run both and reconcile
```

| Task | Confidence | Stakes | Outcome |
|---|---|---|---|
| `artifact_build` | 1.00 | 0.15 | act |
| `repo_sweep` | 0.87 | 0.57 | act |
| `arithmetic_audit` | 0.42 | 0.15 | act: a tie on cheap, checkable work is nothing |
| `estimate_review` | 0.48 | 0.89 | **escalate** |

One decision in five needed more thought, and it was the one that mattered.

**Escalate with head-to-head Nouls, not a bigger Choice.** A spread Choice gave 0.48; pairwise
questions over the same candidates gave clean numbers.

**The gate absorbs run-to-run noise.** The same route returned 0.48 on one run and 0.29 on the
next. Both escalated, because stakes stayed high. Routing on confidence alone flaps; routing on
confidence x stakes is stable. If you must act on a bare confidence, sample it more than once.

**A profile caps the cost, never the rules.** Set the profile once, before the route step of a
loop: `fo.py config set policy.profile cheap|fast|frontier`, or `export FO_PROFILE=P` for the
session. In a Claude Code session, a profile set in the /plugin menu wins over the config (not
over `FO_PROFILE`); `fo.py policy` shows the profile in effect and its source. Then `route`,
`review`, `triage` and `lessons run-round` use the same profile. Do not
change it between them, and do not pass `--profile` to a single command inside a loop: the flag
is for a one-off call. To change the profile, route again. The profile caps the model
tier after the independence filter, and caps the effort. It never relaxes the independence rule, REJECT or ESCALATE. A cap that
would leave a task with no candidate keeps the lowest-tier candidates and says so in `why`.
`frontier` (the default) has no cap. Each decision also gives `reviewers` (how many reviewers the
profile asks for) and the round cap.

---

## 6. Independence is a requirement, not a nicety

**Rule: whoever produced the artefact does not review it. Different vendor, always.**

| Producer | Reviewer options | Ship gate |
|---|---|---|
| Claude | Codex (frontier models, blind); Gemini | Codex frontier reviewers on the same packet: as many as the `reviewers` field of the route (or `fo.py policy`) says. Gemini is an optional third lane |
| Codex | Claude (`opus`, `fable`); Gemini | A Claude review, plus Gemini for a third lane |
| Gemini | Codex; Claude | A Codex review. Verify every Gemini claim first |

The gate closes when every reviewer of that round approves the same commit, in a full-scope
round: a `--scope fix` round never closes the gate (§8). A same-vendor
subagent never counts as the different-vendor review. Routing across models with
complementary error patterns beats the best single model, and correcting for single-model
evaluation cuts error substantially ([Capability Frontier](https://arxiv.org/html/2606.26836v1),
[LLM routing with benchmark datasets](https://arxiv.org/pdf/2309.15789)).

If `fo.py providers` shows only one vendor, say plainly that the review is not independent.

---

## 7. Trust the reasoning, verify the citations

- Take the cross-vendor reviewer's **framing** seriously: it sees classes of problem the
  producer cannot.
- Treat every **specific claim** (file, line, number) as unverified until you open the file.
- **Verify the size, not only the existence.** A real finding with a false size is a wrong
  number. In one measured run a true finding came with a size ask about 2.5x its verified size.
- Verification cuts both ways: record what the code says, not what the reviewer said about it.
  A finding whose invariant is written in the source and unenforced is worth restating at full
  strength.
- Never forward a reviewer's claim to a customer without checking it.

Two frontier models of one vendor can fail in different directions: in a measured estimate
review one found a missing *category*, the other a wrong *line*; neither found the other's.
When two independent reviewers name different top items, do not average them and do not pick
the more confident one: open both files.

Measured hit rates per model and artefact kind: `references/evidence.md`. Record your own in the
ledger's `reviewer-priors.md`; a prior earned on one project is a prior about that project.

---

## 8. The pipelines

**Estimate pipeline:** RECALL lessons -> `fo.py refresh` -> route each task (choice + stakes) ->
write the pricing conventions into every prompt -> PRODUCE (non-overlapping lanes, every claim
with a file:line citation) -> COMPLETE (two critic rounds, different models) -> AUDIT (count
every shared unit once) -> REVIEW (different vendor, adversarial, read-only) -> VERIFY (per claim:
refuter + confirmer, then a decider sizes only the work the code shows is missing) -> ARITHMETIC
(cheap model) -> PRESENT (which model did what, and what changed on review) -> RETRO.

**Code ship-gate loop:**

```
RECALL -> set the profile once, before the route (fo.py config set policy.profile P, or
          export FO_PROFILE=P); in Claude Code a /plugin profile wins over the config (not
          over FO_PROFILE): fo.py policy shows the profile in effect and its source; no
          --profile on a command inside the loop; to change the profile, route again
  -> fo.py route: the `reviewers` field of each decision is the reviewer count
  -> fo.py policy, once: the round cap is the hard limit (profile, max rounds, fix floor); the
     loop budget is in Agile rounds below
  -> a route with review `tests` (0 reviewers): run the check; the design pass and the model
     rounds below do not apply
  -> DESIGN, before the build, optional (the loop budget, Agile rounds below): one cross-vendor
     design pass on the spec (fo.py review of the spec packet). It is not a round of the
     loop: no --round and no run-round row. Then
     run fo.py triage on its answers and resolve every `fix now` item in the spec, or record a
     ruling against it, before the build starts
  -> one feature per gate. Rule of thumb, not measured: split a change with more than one
     feature, or more than about 500 changed lines, into more gates
  -> before the first review: fo.py lessons run-new --id RUN --project <slug> --artefact code
     --title <title> (the run note that keeps the rows of each round)
  -> round 1: full scope (the default), with the reviewer count of the route
  -> per round N: fo.py review --round N on ONE frozen commit (blind, cross-vendor), also with
     one reviewer: fo.py ask adds no label block, so triage cannot sort its answer;
     the label block asks for FINDING | severity | origin | file:line | title lines.
     N is the review round number of this gate: review, triage and run-round get the same N
  -> fo.py triage --round N on the answer files: fix only the `fix now` list, in its
     order; give the `owner decision` list (pre-existing blocker or high) to the owner; write
     the `deferred` list into the run note. Never fix an item that triage
     deferred. The last round (N equals the cap) is still reviewed and triaged. With
     max_rounds 1: review, triage, fix `fix now`, then the STOP choices
  -> above the cap: STOP. Do not start round N+1. Ship with the residue listed, replace the
     mechanism instead of patching it, or ask the owner (--over-cap "REASON" only when the
     owner says go on)
  -> the cap counts review rounds, also --scope fix rounds and rounds that approve. For a
     verification run (many checks of one run that only approve, with no fix between them),
     pass --over-cap "verification checks, no fix" above the cap
  -> the driver opens each cited line; a prescribed fix is a hypothesis
  -> record each reviewer's row now, right after triage and before the next review:
     fo.py lessons run-round RUN --round N (verdict, the cause of the round from a closed
     list, held, refuted, introduced / pre-existing, fix design; --held on every approve
     row). --held on a row is the number of that reviewer's findings that held (0 for a
     reviewer that found nothing), never the round total
  -> a failing test per accepted finding, then the fix
  -> before the next round: sweep the code for the same defect class at other places
  -> prefer removing a mechanism to adding one late in a release
  -> after each fix, at most ONE --scope fix round (the loop budget, Agile rounds below):
     ONE different-vendor reviewer, the
     `effort` field of the route (no separate effort for a re-check). The packet is the fix
     diff, the closure list and the safety rules of the project. Write each closure entry as a
     plain sentence that starts with its earlier severity in lower case and gives its location,
     for example "blocker: saving an untitled draft clears its contents at editor.py:41"; never
     copy a label line or a verdict line. The closure list and the backlog list, as a --residue
     FILE, never hold FINDING or VERDICT in upper case: a reviewer that repeats such a word
     writes a label-like line, and triage then reopens the gate. Known residue goes in
     --residue FILE: only items that the owner accepted, not the deferred list or the backlog
     as they are
  -> after that --scope fix round, or instead of it, the next review is a full-scope round
     (also when the --scope fix round gives a `fix now` item: fix it first).
     --held stays per reviewer, whatever the verdict (triage can give a `fix now` item under
     approve). A clean fix round (every reviewer approves and triage gives no `fix now` item)
     gets verdict approve and cause other, with each reviewer's own --held: the final round
     still follows
  -> the backlog: write into the run note each finding outside the fix that triage gives as
     `deferred` or `owner decision`. In a --scope fix round, an open closure item and a
     protected defect (one that relaxes a safety rule that the packet names) come back as
     introduced: triage gives them as `fix now` at or above the fix floor (fix them, never put
     them in the backlog) and as `deferred` below it
  -> a --scope fix round never closes the gate. Before ship: ONE final full-scope round (no
     --scope) with the reviewer count of the route, on the final commit. Its packet covers the
     change from the original base of the gate to the final commit, and it lists in prose each
     backlog item at blocker or high that is not resolved. The gate closes only when every
     reviewer of that round approves the same commit (the count is the `reviewers` field of the
     route or `fo.py policy`); use cause final_approve only for the round that closes the gate
     (round 1 keeps cause first_review). Round 1 is the final round when it approves with no fix.
     When a full-scope round after a fix still gives `fix now` items: ONE more fix and ONE
     more full-scope round at most, then the STOP choices
  -> keep the last round under the cap for a full-scope round: start a --scope fix round only
     while N is below the cap. Round N equal to the cap is a full-scope round, with the
     reviewer count of the route (review prints the last-round line for it). The cap wins:
     above it, the STOP choices, and the run note says that no final full round ran
  -> execution evidence: tests, device or simulator, real data
-> RETRO
```

**Agile rounds** (design defaults from one run, not measured over many runs; no config key):
route the fix check after the fix exists, with `fo.py route` on the real fix diff. The
fix-scoped round is optional: skip it and go to the full-scope round when the fix adds a
mechanism (a new parse, fallback, lock, cache or flag) or touches a safety rule that the packet
names. A fix-scoped approve is a closure check, never a gate; an approve by a small-tier
reviewer at low effort gives no evidence about new code. Two rounds that find the same defect
class in the same mechanism: no patch round. Replace or remove the mechanism: write one
invariant, and run one design pass on the new design before code. The loop budget: one
optional design pass (one reviewer, before code; only for a change that touches a safety rule
or a route with reviewers, never for a route that gives `review=tests`), round 1 at full scope,
then after each fix at most ONE --scope fix round (optional), then a full-scope round.
When a full-scope round after a fix still gives `fix now` items: ONE more fix and ONE more
full-scope round at most, then the STOP choices (ship with the residue listed, replace the mechanism, or
ask the owner). The round cap still wins: above it, the STOP choices. Details:
`references/pipeline.md`.

Rules that keep it honest: lanes never overlap; every produced claim carries a citation; the
reviewer is read-only; say who did what, and show before and after when a number changed.
Full diagrams, the parallel feature graph and the reasoning: `references/pipeline.md`.

---

## 9. Throughput: more tasks in less time

Follow these rules in this order. The first ones are expected to save the most time.

1. **Measure first.** Record each stage: `fo.py lessons run-time RUN --stage <write|check|review|
   verify|fix|integrate|wait|other> --seconds N`. `run-close` prints the time per stage and the
   slowest stage. Work on the slowest stage, not on the stage you guess.
2. **Fewer review rounds.** Write the acceptance check (`verify`) and the invariant before the
   work starts. Do not wait until case-by-case patches keep finding new edges.
3. **Review by stakes.** Follow the `review` field of each route decision. `tests` (stakes below
   0.50 and `verifiable_by_code` is FULLY): run the check, no model review. `one`: one
   different-vendor reviewer. `two` (stakes 0.50 or above): the ship gate of §6.
4. **One review for many tasks.** Merge small tasks through one `integrate` task, and run the
   tests after each merge. Then do one blind cross-vendor review of the one merged, frozen
   commit. Risk: a bigger packet can hide defects. Record held and missed findings in the run note.
5. **Unblock the driver.** Give each reviewer finding to cheap verifier agents in parallel: one
   refuter, one confirmer. The driver decides, and still opens the file for every finding it
   accepts (§7).
6. **No waiting between stages.** A task goes to its check when it is ready, not when its wave
   ends. Start all blind reviewers at once (as many as the `reviewers` field says), for example
   for a Claude producer with two: `fo.py review --reviewers codex:gpt-6.1-sol,codex:gpt-6-astra --prompt-file packet.md --cwd <repo> --round N`.
   It exits 0 only when every reviewer has status `ok`; any other status is no verdict, so run
   it again. Run long asks in the background.
7. **Less effort on low stakes.** Follow the `effort` field (`low` below stakes 0.50, else
   `high`): pass it as `--effort` to `fo.py ask` or `fo.py review`, and use the smaller model the
   route picks.
8. **Parallel writers.** `fo.py plan tasks.json` checks the task graph and prints waves. Run one
   wave at a time, one worktree per writer task. A writer touches only its `writes`. Parallel work
   helps only for independent tasks; tasks that depend on each other run in order. A wave has at
   most one `heavy` task (simulator or cold build).
9. **Fail early.** Run `fo.py doctor --live` and `fo.py route --check tasks.json` before the run.

Task fields for `plan`, all optional: `kind` (`produce`, `validate`, `review`, `integrate`),
`depends_on` (task ids), `writes` (repo-relative path globs), `verify` (the command that proves the
task is done), `heavy`. `plan` and `route --check` refuse (exit 1, `problem:` lines) a cycle, an
unknown dependency, overlapping `writes` with no dependency between the tasks, a `produce` task
with `writes` and no `verify`, a `review` task with no `depends_on`, and two or more writers with
no `integrate` task that depends on all of them.

No speed gain from these rules is measured yet. The 0.50 threshold reuses the gate's stakes floor
and is not measured. There is no write path to another vendor: writers are the host's own agents,
and other vendors review read-only.

---

## 10. The learning loop

Every run reads the ledger first and writes back at the end. Write notes only through
`fo.py lessons`: it locks the folder, writes atomically, links lessons and runs both ways, and
computes each lesson's status (candidate -> confirmed at 2 runs -> disputed when contradicted).

1. **RECALL** before routing: `fo.py lessons recall --tags <kind>,<project>`, and read
   `reviewer-priors.md`. Put every lesson that applies into the plan and the prompts.
2. **RECORD** during the run: `fo.py lessons run-new --id <YYYY-MM-DD>-<project>-<name>
   --project <project> --artefact <estimate-raw|estimate-verified|code|schedule|content|other>
   --title "..."`. Record each review round only with `fo.py lessons run-round RUN --round N
   --reviewer <exact id> --verdict <approve|request_changes|no_verdict> --cause <cause> --held <count>`,
   one row per reviewer, as the round ends. Pass `--held` on every approve row: `--held` on a row
   is the number of that reviewer's findings that held (0 for a reviewer that found nothing),
   never the round total. Do not add round rows by hand. Add `--findings`, `--refuted` (after you
   opened the code), `--introduced N --preexisting N` and `--fix-design yes|no`. To change a
   row, run it again with `--replace`.
   The cause is what the round found, and every row of a round has the same cause:
   `first_review` (round 1, always), `fix_regression`, `incomplete_fix`, `same_class`,
   `original_defect`, `old_debt`, `refuted_only`, `reviewer_disagreement`, `packet_error`,
   `no_verdict` (only on a row with verdict `no_verdict`; the rerun keeps the round number),
   `final_approve` (the last round only), `other`. The rules: `fo.py lessons run-round --help`.
   Before a new round, sweep for the same defect class at other places, so the next round does
   not find it (`same_class`). Record stage times with `fo.py lessons run-time` (§9).
3. **RETRO** before you report done: what converged it, what wasted rounds, what slipped past
   every reviewer, which prior was wrong. Turn each answer into `reinforce`, `contradict` or
   `add` (in that order of preference), then `run-close` and `lint`. `run-close` prints the
   rounds per cause and the avoidable rounds (the cause is `fix_regression`, `incomplete_fix`,
   `same_class`, `packet_error` or `no_verdict`). Over a week: `fo.py lessons rounds --since
   <YYYY-MM-DD>`: shares over the recorded rounds, verdicts, and counts per reviewer.

A lesson is about how to orchestrate models, never a project fact. No evidence, no lesson. No
secrets, tokens, emails or customer content in the ledger. Command details:
`references/ledger.md`. The maintainer's confirmed rules, as priors: `references/rules.md`.

---

## 11. Do not use this skill when

- The task is small, obvious, or cheap to redo. Orchestration costs more than the work.
- Nobody will act on the answer. Second opinions are for decisions, not curiosity.
- You have not read the primary source yet. **No amount of model routing substitutes for
  opening the file.** Route the reading; do not route around it.

---

## Reference

- `scripts/fo.py`: `install`, `setup`, `doctor`, `providers`, `ask`, `review`, `refresh`, `route`,
  `plan`, `jev ping`, `lessons`, `config`, `telemetry`
- `data/roster.json`: the dated model roster (override per user)
- `references/providers.md`: transports, `fo.py ask`, CLI flags, failure signs
- `references/evidence.md`: the measured runs behind §4 to §7
- `references/pipeline.md`: the three pipelines in full: estimate, code ship gate, parallel feature graph
- `references/ledger.md`: every `fo.py lessons` command
- `references/rules.md`: confirmed rules from the maintainer's ledger
- TypeSafe docs: <https://docs.typesafe.ai/llms.txt>. OpenJev: <https://github.com/razorback16/openjev>
