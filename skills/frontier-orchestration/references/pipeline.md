# Pipelines

## Estimate pipeline

```
 RECALL  fo.py lessons recall + reviewer priors; put what applies into prompts
                                          |
 fo.py refresh: reachable models --> fo.py route: Jev routes each task (choice + stakes)
                                          |
                        +-----------------+------------------+
                        |                                    |
        confidence >= 0.8  or  stakes < 0.5          escalated decision
                 act on the route                head-to-head Nouls or an ensemble
                        |                                    |
                        +-----------------+------------------+
                                          |
              CONVENTIONS  write the pricing rules into every prompt first
              PRODUCE      fan out on non-overlapping lanes; every claim cites file:line;
                           per lane a citation checker and a sizing skeptic
              COMPLETE     critic, two rounds, on different models; price and check each gap
              AUDIT 1      ledger: every shared unit counted once
              REVIEW       different vendor, adversarial, read-only
              VERIFY       per claim: refuter + confirmer, then a decider that sizes only
                           the work the code shows is missing
              AUDIT 2      dedupe verified deltas against late gaps
              ARITHMETIC   a cheap model checks the arithmetic
              PRESENT      state which model did what, and what changed on review
              RETRO        run note + lessons: reinforce, contradict, add
```

## Code ship-gate loop

```
RECALL -> set the profile once, before the route: fo.py config set policy.profile P, or
          export FO_PROFILE=P for the session; pass no --profile to a command inside the loop;
          keep the profile for route, review, triage and run-round; to change it, route again
  -> fo.py route: the `reviewers` field of each decision is the reviewer count
  -> fo.py policy, once: the round cap is the hard limit (default 6; a large change sets
          policy.max_rounds, up to 50, before the loop starts); the loop budget is in Agile
          rounds below
  -> a route with review `tests` (0 reviewers): run the check; the design pass and the model
     rounds below do not apply
  -> DESIGN, before the build: one cross-vendor design pass on the spec (fo.py review of the
     spec packet). It is not a round of the loop: no --round and no run-round row. Then
     run fo.py triage on its answers and resolve every `fix now` item in the spec, or record a
     ruling against it, before the build starts
  -> one feature per gate. Rule of thumb, not measured: split a change with more than one
     feature, or more than about 500 changed lines, into more gates
  -> before the first review: fo.py lessons run-new --id RUN --project <slug> --artefact code
     --title <title> (review --run refuses a run note that does not exist)
  -> round 1: full scope (the default), with the reviewer count of the route
  -> per round N (the round number of the run note): fo.py review --run RUN --round N on ONE
     frozen commit (blind, cross-vendor), also with one reviewer (fo.py ask adds no label
     block, so triage cannot sort its answer); the label block asks for one
     FINDING | severity | origin | file:line | title line per finding (origin: introduced or
     pre-existing) and one VERDICT line
  -> the round cap counts fix rounds: the earlier rounds of the run note with a
     request_changes row or a held finding; an approve round with Held 0 (one check) never
     counts. The cap uses the count only when the run note proves it (every earlier round
     recorded, --held on every approve row: references/ledger.md); else it counts N.
     review --run prints K on its first stderr line (K is the fix-round count plus 1, or N
     when the note does not prove the count). It is a snapshot: record every reviewer row of
     a round before you start the next review
  -> above the cap (K above the cap; with a proven count: the fix-round count is at the cap
     or more): STOP. Ship with the residue
     listed in the run note, replace the mechanism instead of patching it, or ask the owner.
     Only the owner's go gives --over-cap "REASON"
  -> K at the cap (with a proven count: the fix-round count is the cap minus 1): the last round; only findings at
     the last-round floor (the stricter of the fix floor and high) reopen the gate
  -> fo.py triage --round K <answer files>: fix only the `fix now` list, in its order; give the
     `owner decision` list (pre-existing blocker or high) to the owner; write the `deferred`
     list into the run note. Never fix an item that triage deferred. With max_rounds 1:
     review, triage, fix `fix now`, then the STOP choices
  -> the driver opens each cited line; a prescribed fix is a hypothesis until reproduced
  -> record each reviewer's row now, right after triage and before the next review:
     fo.py lessons run-round RUN --round N --reviewer <exact id>
     --verdict <approve|request_changes|no_verdict> --cause <cause> --findings N --held N
     --refuted N --introduced N --preexisting N --fix-design yes|no (never a row by hand;
     --held on every approve row: the `fix now` count, 0 for a clean round)
  -> a failing test per accepted finding, then the fix
  -> before the next round: sweep the code for the same defect class at other places
  -> the driver states the fix design; prefer removing a mechanism, or matching the baseline,
     over adding a queue, wrapper or cache late in a release
  -> when case-by-case patches keep finding new edges, stop: write one invariant and review
     the code against it
  -> optional: Gemini as a third blind lane on the same commit; it informs, it does not gate
  -> after each fix, at most ONE --scope fix round (the loop budget, Agile rounds below):
     ONE different-vendor reviewer, the
     `effort` field of the route (no separate effort for a re-check). The packet is the fix
     diff, the closure list and the safety rules of the project (for this tool: the
     independence rule, REJECT, ESCALATE, the round cap and telemetry). Write each closure
     entry as a plain sentence that starts with its earlier severity in lower case and gives
     its location, for example "blocker: saving an untitled draft clears its contents at
     editor.py:41"; never copy a label line or a verdict line. The closure list and the
     backlog list, as a --residue FILE, never hold FINDING or VERDICT in upper case: a
     reviewer that repeats such a word writes a label-like line, and triage then reopens the
     gate. Known residue goes in --residue FILE: only items that the owner accepted, not the
     deferred list or the backlog as they are
  -> the three numbers of a fix round, together:
     fo.py review --scope fix --run RUN --round N (N: the ledger round),
     fo.py triage --round K (K: the fix round that review prints),
     fo.py lessons run-round RUN --round N
  -> after that --scope fix round, or instead of it, the next review is a full-scope round
     (also when the --scope fix round gives a `fix now` item: fix it first).
     When triage gives any `fix now` item,
     record the round with --held above 0, whatever the verdict: it is a fix round for the
     round cap. A clean fix round (every reviewer approves and triage gives no `fix now` item)
     gets verdict approve and cause other, with --held 0: the final round still follows
  -> findings outside the fix reach triage as pre-existing (`deferred` or `owner decision`):
     write them into the run note as the backlog
  -> a --scope fix round never closes the gate. Before ship: ONE final full-scope round (no
     --scope) with the reviewer count of the route, on the final commit. Its packet covers the
     change from the original base of the gate to the final commit, and it lists in prose each
     backlog item at blocker or high that is not resolved. The final round labels the origin
     against that base, so a defect that an earlier fix made comes back as introduced. The gate
     closes only when every reviewer of that round approves the same commit (the count is the
     `reviewers` field of the route or `fo.py policy`); use cause final_approve only for the
     round that closes the gate (round 1 keeps cause first_review). Round 1 is the final round when it approves with no fix. A
     final round with `fix now` items: fix, at most one --scope fix round, then a full-scope
     round again.
     Re-review after any change
  -> keep the last round under the cap for the final round: start a --scope fix round only
     while K is below the cap. When K equals the cap, that round is the final full-scope
     round, with the reviewer count of the route (K: the number that review prints; at K
     equal to the cap it prints the last-round line). The cap wins: above it, the STOP
     choices, and the run note says that no final full round ran.
     With max_rounds 1 the STOP choices come after round 1
  -> execution evidence: tests, device or simulator, real data, machine under load
-> RETRO
```

## Agile rounds

Design defaults from one run, not measured over many runs. No config key: the driver follows
them.

- Route the fix check after the fix exists. Run `fo.py route` on the real fix diff (its size, its
  files and the safety rules that it touches), not before the loop starts.
- A fix-scoped round (`--scope fix`) is optional. Skip it and go to the full-scope round
  when the fix adds a mechanism (a new parse, fallback, lock, cache or flag) or touches a safety
  rule that the packet names.
- A fix-scoped approve is a closure check, never a gate. An approve by a small-tier reviewer at
  low effort gives no evidence about new code: it only says that the closure list reads as
  closed.
- Two rounds that find the same defect class in the same mechanism: stop patching. Write one
  invariant, redesign the mechanism, and run one design pass on the new design before code.
- The loop budget: one design pass (one reviewer, before code, for a change that touches a
  safety rule), round 1 at full scope, then after each fix at most ONE --scope fix round; after
  it, or instead of it, the next review is a full-scope round. When that --scope fix round gives
  a `fix now` item, fix it; the next review is still the full-scope round, not a second --scope
  fix round. The round cap still wins: above it, the STOP choices (ship with the residue listed,
  replace the mechanism, or ask the owner).

## Policy profiles

A profile is one row of fixed knobs. `fo.py policy` prints the profile in effect and where it
came from (the `--profile` flag, `FO_PROFILE`, the `policy` section of the config, or the
default `frontier`). The values are design defaults, not measured results.

| knob | cheap | fast | frontier |
|---|---|---|---|
| highest tier when stakes < 0.50 | mid | mid | any |
| highest tier when stakes >= 0.50 | frontier | frontier | any |
| reviewers when the route says `two` | 1 (2 when stakes >= 0.80) | 2 | 2 |
| effort cap | medium (high when stakes >= 0.80) | low (medium when stakes >= 0.80) | none |
| review timeout default (seconds) | 1800 | 900 | 1800 |
| `max_rounds` default | 3 | 3 | 6 |
| `fix_floor` default | high | high | medium |
| `fix_order` default | introduced, pre-existing | introduced, pre-existing | introduced, pre-existing |

- The tier cap applies after the independence filter. It never relaxes the independence rule,
  REJECT or ESCALATE: the decision without the cap is the floor, so a near-tie that escalates
  without the cap still escalates. A cap that would leave no candidate keeps the lowest-tier
  candidates. The judge (`jev`, tier `judge`) is within every cap. The cap reads a model name
  with the same rule as the rest of the route (the roster id or an alias); any other name, also
  an exact id, has unknown tier and counts as above the cap.
- A route is one engine request. With `cheap` or `fast` it asks up to two more questions per task
  in that request: the choice over each capped set of candidates (below 0.50 stakes,
  at or above 0.50) that differs from a set already asked. No second request, no added round
  trip. The stakes answer selects the choice answer; the model, the confidence and `why` come
  from it. A missing or bad answer fails the route as without a profile (exit 1).
- `fo.py review --profile P` uses the profile's timeout and effort cap as defaults. An explicit
  `--timeout` or `--effort` wins. It never drops a reviewer that you listed.
- The fix rule: an introduced finding is fixed in the loop when its severity is at or above the
  fix floor. A pre-existing finding (not caused by this change) never reopens the gate and is
  never in `fix now`: at blocker or high it goes to the `owner decision` list, else it is
  deferred. An introduced finding below the floor is deferred: it goes into the run note and
  does not reopen the gate. `fix_order` sets the order of the origins inside each list.
- The round cap counts fix rounds: the earlier rounds of the run note with a request_changes row
  or a held finding (a Held value above 0). An approve round with Held 0, such as one check per
  round, never counts. The cap uses this count only when the run note proves it; else it counts
  the round number. The note proves it for round N when its Rounds section is the table that
  `run-round` writes and nothing else (with no code fence or `<!--` before its end), every round 1 to N-1 has a row with a verdict, and every
  approve row of those rounds has a Held number (references/ledger.md). So pass `--held` on every
  approve row. A missing row of a second reviewer cannot be seen: a known limit.
  `fo.py lessons run-round`, `fo.py lessons rounds` and `fo.py review --run RUN --round N` use
  the same K: the fix-round count plus 1 when the note proves it, else N. `review --run` prints
  K on its first stderr line. A note that does not prove the count is not refused: one stderr
  line says why, and the cap counts N.
  Without `--run`, `--round N` is your own count of review rounds of this change. Record round N-1
  with `run-round` before you start the review of round N with `--run`, or the count is short:
  record every reviewer row of a round with `run-round` before you start the next review. The
  count of `review --run` is a snapshot; `run-round` counts again under the ledger lock, and that
  count decides. `fo.py triage` has no `--run`: pass `fo.py triage --round K`.
- On the last round (K equal to the round cap; without `--run`, N equal to the round cap) the
  floor is the stricter of the fix floor and high. The last round never fixes more than the
  rounds before it.
- `fo.py triage` reads exact lines only. It splits the answer into lines with the Python
  `str.splitlines()` rule (a line feed, a carriage return, the two together, and some other line
  end characters), removes the white space at the start and at the end of a line, and
  changes no other character. Then each line is one of four kinds:
  - an exact finding: the whole line is
    `FINDING | <severity> | <origin> | <file>:<line> | <title>`, with one space before and after
    each pipe. The severity is `blocker`, `high`, `medium` or `low`, and the origin is
    `introduced` or `pre-existing`, in lower case. The location has no space and ends with a
    colon and one or more digits. Triage compares the location as exact text, so `app.py:01` and
    `app.py:1` are two locations. The title is not empty and does not contain FINDING or VERDICT in
    upper case.
  - an exact verdict: the whole line is `VERDICT | approve` or `VERDICT | request_changes`.
  - label-like: any other line that contains FINDING or VERDICT in upper case, at any place (also
    `PATHFINDING`). Triage never reads such a line. An answer with one or more of these lines
    gives one unlabelled `fix now` item ("N line(s) look like labels but are not exact: read the
    answer"), which quotes the first of them. So a label in a Markdown table, after a list
    marker, in bold, in backticks or after a quote mark fails closed.
  - prose: every other line. Triage never reads prose. So a defect written only in prose is
    outside what triage can see. The driver still reads every answer.
- The label block that `fo.py review --labels` adds tells the reviewer this form. It writes the
  two label words only in lower case, so an echo of the block has no label-like line.
- `fo.py review` adds only fixed blocks, in this order: the packet, the known residue
  (`--residue FILE`), the fix-round block (`--scope fix`), the severity scale and the label block.
  `--labels` (the default) adds the severity scale and the label block. No block has a label word
  in upper case. `--residue FILE` is UTF-8 text of at most 8192 bytes, with no NUL byte and no line
  that has FINDING or VERDICT in upper case; a reviewer that repeats such a line would write a
  label line. The residue block says that the safety rules of the packet come first: a reviewer
  reports a defect that relaxes one, also when the residue names it. Only the fix-round block
  gives such a defect the origin introduced at any place; in a full-scope round the label block
  alone decides the origin, so such a defect from before the gate is pre-existing and goes to
  `owner decision`. In the fix-round block, the closure rule comes before the origin rules: an
  open closure item comes back with the severity written in its entry and the origin
  introduced, also when the residue names it.
  `--no-labels` with `--residue` or `--scope fix` is refused. In a fix round, "pre-existing" means
  "not on the closure list and not in the fix diff", so the `--preexisting` counts of fix rounds
  in the run note are higher than those of full-scope rounds.
- The verdict of an answer is `approve` only when it has one or more exact verdict lines, all of
  them `VERDICT | approve`, and no label-like line. Else it is `request_changes`, also when there
  is no verdict line.
- The backstop: an answer with the verdict `request_changes` always gives at least one `fix now`
  item. When it has no label-like line and its labelled findings give none, triage adds one
  unlabelled item for that answer ("request_changes with no labelled finding at or above the
  floor: read the answer").
- Two findings merge into one item only when they have the same `file:line` and the same origin.
  The item has the highest severity that one reviewer gave for that origin, and it keeps every
  distinct title (`titles` in the JSON, `also:` lines in the text). Titles and locations are
  compared exactly: `./a.py:1` and `a.py:1` are two items.
- The config keys `policy.max_rounds`, `policy.fix_floor` and `policy.fix_order` override the
  profile's value. `fo.py lessons run-round` uses `FO_PROFILE` or the config (it has no
  `--profile` flag). So a loop sets the profile once, before the route, with
  `fo.py config set policy.profile P` or `export FO_PROFILE=P` for the session, and passes no
  `--profile` to `route`, `review` or `triage`. The flag is for a one-off call. To change the
  profile, route again. Without `export`, the value does not reach the commands that the shell
  starts.
- `fo.py config get` and `fo.py config show` do not show `FO_PROFILE`. `FO_PROFILE` applies on
  top of the config: `fo.py policy` shows the profile in effect and its source.
- A flag with a value is read the same way in `route`, `review`, `policy`, `triage`, `setup` and
  `lessons run-round`: `--flag value` or `--flag=value`. A flag given twice, a blank value, or a
  value that starts with `--` is refused. A bare `--` is refused. A value that starts with one
  `-` is read as each command read it before this change, and `-h` or `--help` anywhere before a
  bare `--` shows the help and does no work, also in the place of a value.

## Parallel feature graph

Use it when one feature splits into several tasks. Writers are the host's own agents. Other
vendors only review, read-only.

```
RECALL + fo.py doctor --live + fo.py route --check tasks.json      (fail early)
  -> PLAN      fo.py plan tasks.json: every task has kind, depends_on, writes, verify, heavy;
               it refuses a cycle, an unknown dependency, overlapping writes with no
               dependency, a produce task with writes and no verify, a review task with
               no depends_on, and two or more writers with no integrate task over all
  -> DESIGN    route the tasks first (fo.py route); when the review tier is one or two: the
               design pass of the ship-gate loop on the spec, before the writers start
  -> per wave (one wave at a time, at most one heavy task per wave):
       writers in parallel, one worktree per writer task, each touches only its writes
       -> each task's verify runs as soon as that task is ready, not when the wave ends
  -> INTEGRATE one merge at a time; run the tests after each merge
  -> route: read the review tier of the decision
       tests -> run the check, no model review: no design pass and no model rounds
       one   -> one different-vendor reviewer, also with fo.py review --round N
       two   -> ship gate: blind different-vendor reviewers; launch as many as the
                `reviewers` field of the decision says (a profile can make it 1)
  -> before the first review: fo.py lessons run-new --id RUN --project <slug> --artefact code
     --title <title> (review --run refuses a run note that does not exist)
  -> fo.py review --reviewers ... --run RUN --round N on the ONE frozen merged commit (all
     reviewers start at once; only status ok on every reviewer is a verdict); then
     fo.py triage --round K (K: the fix round that review prints)
  -> per finding: verifier agents in parallel (one refuter, one confirmer); the driver decides
     and opens the cited file for every finding it accepts
  -> record each reviewer's row now, before the next review:
     fo.py lessons run-round RUN --round N (verdict, cause, held, refuted; --held on every
     approve row); the next review --run counts from these rows
  -> fix: a failing test first, then the fix; then at most ONE --scope fix round on the new
     frozen commit (--round N+1, ONE different-vendor reviewer), or none; after it, the next
     review is a full-scope round, also after a fix of its findings (the loop budget of the
     ship-gate loop); record the rows of
     each round with run-round before the next review. Before each round,
     K is the fix-round count plus 1, or N when the note does not prove the count (the
     number that review prints):
       K below the cap -> the next round can be a fix round
       K at the cap -> the next round is the final full-scope round, not a fix round
  -> ONE final full-scope round on the final commit, with the reviewer count of the decision,
     until every reviewer of that round approves the same commit. With max_rounds 1: review,
     triage, fix `fix now`, then the STOP choices (no round 2)
-> RETRO      stage times (fo.py lessons run-time); run-close shows the slowest stage and the
             avoidable rounds
```

Research behind the shape (links only; no number from them is used here):

- [Towards a Science of Scaling Agent Systems](https://arxiv.org/abs/2512.08296): parallel work
  helps independent tasks; coordination cost grows on sequential ones.
- [VeriMAP](https://arxiv.org/html/2510.17109v1): the planner writes a check for each node.
- [VMAO](https://arxiv.org/abs/2603.11445): plan, execute, verify, replan.

## Rules that keep it honest

- Lanes must not overlap. Two agents on the same files produce contradictory findings and
  double counting.
- Every produced claim carries a citation. A claim with no file:line is a guess.
- The reviewer is read-only. It advises; the driving session owns acceptance.
- Say who did what. If a number changed after review, show the before and after. A report that
  hides its own corrections is less trustworthy, not more.
- Model review does not replace execution. Run the change.
- One simulator-booting or cold-build lane per machine. Check free disk first.
- Write the `verify` check and the invariant before the work starts, not after review rounds.
- Run tasks in parallel only when they are independent. A task that depends on another runs
  after it.
- A writer touches only its `writes`. Two writers on overlapping paths need a dependency.
- One review of the merged frozen commit replaces one review per small task, but a bigger packet
  can hide defects. Record held and missed findings in the run note.
- Follow the `review` tier of the route. `tests` means a code check, not a model review.
- `fo.py review` gives a verdict only when every reviewer has status `ok`. Run it again on any
  other status; never count it as approve or block.
- Record stage times. Make the slowest stage faster first. No speed gain is measured yet.
- Record every review round only with `run-round`, one row per reviewer, with the cause of the
  round. Do not add round rows by hand; `--replace` changes a row. A cause in free text cannot be
  counted. `fo.py lessons rounds --since <date>` counts the avoidable rounds over a week, and the
  findings, held and refuted per reviewer.
- Before a new round, sweep for the same defect class at other places. A round that only finds
  the same class again (`same_class`) is avoidable.
