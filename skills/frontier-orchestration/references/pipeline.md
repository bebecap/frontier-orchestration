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
RECALL -> budget rounds by change kind
          (2-3 for a small content or UI gate, 4-7 for privacy or data safety,
           up to about 20 for a new consent flow or state machine)
  -> per round: blind cross-vendor review of ONE frozen commit;
     every finding labelled INTRODUCED or PRE-EXISTING
     (block only on introduced high or medium; send pre-existing items to the owner as decisions)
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
       two   -> ship gate: two blind different-vendor reviewers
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
