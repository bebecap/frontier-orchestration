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
RECALL -> fo.py policy, once: the round cap is the budget (default 6; a large change sets
          policy.max_rounds, up to 50, before the loop starts)
  -> per round N: fo.py review --round N on ONE frozen commit (blind, cross-vendor);
     the label block asks for one FINDING | severity | origin | file:line | title line per
     finding (origin: introduced or pre-existing) and one VERDICT line
  -> round N above the cap: STOP. Ship with the residue listed in the run note, replace the
     mechanism instead of patching it, or ask the owner. Only the owner's go gives
     --over-cap "REASON"
  -> round N at the cap: the last round; only blocker or high findings reopen the gate
  -> fo.py triage --round N <answer files>: fix the `fix now` list in its order (introduced
     first, then severity high to low); write the `deferred` list into the run note
  -> the driver opens each cited line; a prescribed fix is a hypothesis until reproduced
  -> record each reviewer's row: fo.py lessons run-round RUN --round N --reviewer <exact id>
     --verdict <approve|request_changes|no_verdict> --cause <cause> --findings N --held N
     --refuted N --introduced N --preexisting N --fix-design yes|no (never a row by hand)
  -> a failing test per accepted finding, then the fix
  -> before the next round: sweep the code for the same defect class at other places
  -> the driver states the fix design; prefer removing a mechanism, or matching the baseline,
     over adding a queue, wrapper or cache late in a release
  -> when case-by-case patches keep finding new edges, stop: write one invariant and review
     the code against it
  -> optional: Gemini as a third blind lane on the same commit; it informs, it does not gate
  -> repeat until both blind reviewers approve the same commit; re-review after any change
  -> execution evidence: tests, device or simulator, real data, machine under load
-> RETRO
```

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
  candidates. The cap finds a model by its roster id, an alias or its exact id; a model of
  unknown tier counts as above the cap.
- `fo.py review --profile P` uses the profile's timeout and effort cap as defaults. An explicit
  `--timeout` or `--effort` wins. It never drops a reviewer that you listed.
- The fix rule: a finding is fixed in the loop when its severity is at or above the fix floor.
  A pre-existing finding (not caused by this change) is fixed in the loop only at blocker or
  high. Every other finding is deferred: it goes into the run note and does not reopen the gate.
- On the last round (N equal to the round cap) the floor is the stricter of the fix floor and
  high. The last round never fixes more than the rounds before it.
- `fo.py triage` fails closed. A line that has the word FINDING or VERDICT (in any case, with
  any Markdown around it) must be exactly one complete label line. Every other such line goes to
  `fix now` as an unlabelled item: text before the word, a plural, a second FINDING on the same
  line, a bad cell, or prose such as "no further findings". A line that starts with a severity
  word and a colon or a pipe (`BLOCKER: ...`) is unlabelled too. A missing VERDICT line, and
  `request_changes` with no FINDING line, are unlabelled items. A label line in a table row, in
  bold, in a heading or after a check box is read as a label line.
- A VERDICT word on any line that says `request_changes` makes the answer `request_changes`, also
  when that line does not parse. Two verdicts that do not agree are `request_changes`.
- Two findings at the same `file:line` become one item with the highest severity. The item keeps
  every distinct title (`titles` in the JSON, `also:` lines in the text), so two defects at one
  line both stay visible.
- The config keys `policy.max_rounds`, `policy.fix_floor` and `policy.fix_order` override the
  profile's value. `fo.py lessons run-round` uses `FO_PROFILE` or the config (it has no
  `--profile` flag), so set the profile there when you use `fo.py review --profile`.

## Parallel feature graph

Use it when one feature splits into several tasks. Writers are the host's own agents. Other
vendors only review, read-only.

```
RECALL + fo.py doctor --live + fo.py route --check tasks.json      (fail early)
  -> PLAN      fo.py plan tasks.json: every task has kind, depends_on, writes, verify, heavy;
               it refuses a cycle, an unknown dependency, overlapping writes with no
               dependency, a produce task with writes and no verify, a review task with
               no depends_on, and two or more writers with no integrate task over all
  -> per wave (one wave at a time, at most one heavy task per wave):
       writers in parallel, one worktree per writer task, each touches only its writes
       -> each task's verify runs as soon as that task is ready, not when the wave ends
  -> INTEGRATE one merge at a time; run the tests after each merge
  -> route: read the review tier of the decision
       tests -> run the check, no model review
       one   -> one different-vendor reviewer
       two   -> ship gate: blind different-vendor reviewers; launch as many as the
                `reviewers` field of the decision says (a profile can make it 1)
  -> fo.py review --reviewers ... on the ONE frozen merged commit (all reviewers start at once;
     only status ok on every reviewer is a verdict)
  -> per finding: verifier agents in parallel (one refuter, one confirmer); the driver decides
     and opens the cited file for every finding it accepts
  -> fix: a failing test first, then the fix; re-review the new frozen commit
-> RETRO      stage times (fo.py lessons run-time) and round causes (fo.py lessons run-round);
             run-close shows the slowest stage and the avoidable rounds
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
