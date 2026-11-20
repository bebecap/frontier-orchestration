# The learning ledger

A plain folder of Markdown notes (Obsidian-compatible). Default location:
`~/.local/share/frontier-orchestration/ledger`. Put it in a vault with
`fo.py config set ledger.path ~/Vault/learning/frontier-orchestration` and, to write the activity
log into the vault's own log, `fo.py config set ledger.log ~/Vault/log.md` (that file must exist).
Both must be full paths (they start with `/` or `~`); a relative path is a config error.

```
<ledger>/
    README.md                   hub
    reviewer-priors.md          measured hit rates per model x artefact kind (fill by hand)
    lessons/fo-L###-<slug>.md   one lesson: rule, why, how to apply, evidence, counter-evidence
    runs/fo-run-<id>.md         one run: routing, rounds (with cause) and timing tables, retro answers, lessons touched
    log.md                      newest-first activity log
```

## Commands

```
fo.py lessons init
fo.py lessons recall [--tags a,b] [--kind k] [--all] [--limit N]
fo.py lessons run-new --id YYYY-MM-DD-project-name --project SLUG \
                      --artefact estimate-raw|estimate-verified|code|schedule|content|other --title "..."
fo.py lessons add --slug s --rule "<one imperative sentence>" --why "..." --kind KIND \
                  --tags a,b --run RUN --evidence "..." [--source PATH] [--apply "trigger -> action"]
fo.py lessons reinforce FO-L007 --run RUN --evidence "what happened" [--source PATH]
fo.py lessons contradict FO-L007 --run RUN --evidence "what broke it" [--source PATH]
fo.py lessons retire FO-L007 --reason "..."
fo.py lessons run-time RUN --stage STAGE --seconds N [--note "..."]
fo.py lessons run-round RUN --round N --reviewer ID --verdict approve|request_changes|no_verdict \
                        --cause CAUSE [--findings N] [--held N] [--refuted N] [--note "..."]
fo.py lessons run-close RUN
fo.py lessons rounds [--since YYYY-MM-DD] [--json]
fo.py lessons lint
```

Kinds: routing, reviewer-prior, review-loop, fix-design, verification, estimating, scheduling,
harness, release.

- `recall` without `--tags` prints confirmed lessons, then disputed ones (flagged "re-check");
  `--all` adds candidates. With `--tags` it includes matching candidates.
- `add` refuses a rule that looks like an existing one: reinforce that one instead.
- `--source` must be a durable path (the ledger or a repository), never a scratch folder.
- Free text is folded to one line, so it cannot create a heading or a fake frontmatter key.
- Every write is atomic under one folder lock.

## Stage timing

Purpose: find the slowest stage before you change the process. Without a number, speed work is a
guess.

`run-time` adds one row to the Timing table of a run note: the stage, the wall-clock seconds and
an optional note. Stages: write, check, review, verify, fix, integrate, wait, other. Seconds is a
number of 0 or more; one decimal is kept. A pipe in the note becomes `/`, so the table stays
whole. A run note from before this table gets the Timing section when you add its first row.
A closed run accepts rows too, as the other run writers do.

`run-close` then prints the total, the seconds per stage from high to low, and the slowest stage.
`lint` reports a timing row with an unknown stage or a seconds value that is not a number.

```
fo.py lessons run-time 2026-11-20-demo-cache --stage write --seconds 540
fo.py lessons run-time 2026-11-20-demo-cache --stage review --seconds 1260 --note "2 rounds"
fo.py lessons run-time 2026-11-20-demo-cache --stage verify --seconds 300
fo.py lessons run-close 2026-11-20-demo-cache
```

```
2026-11-20-demo-cache closed
timing: 2100 s recorded
  review     1260 s
  write      540 s
  verify     300 s
slowest stage: review (1260 s, 60% of the recorded time)
```

## Round causes

Purpose: count which review rounds were avoidable. A cause in free text cannot be counted, so
each round row has one cause from a closed list.

`run-round` adds one row to the Rounds table of a run note: the round number, the reviewer (the
exact model id), the verdict, the cause, and optional findings, held, refuted and note. Call it
once per reviewer, as the round ends. Several reviewers in one round are several rows with the
same round number.

| Cause | When |
|---|---|
| `first_review` | round 1 of a commit that was never reviewed |
| `fix_regression` | the last fix made a new defect |
| `original_defect` | a real defect in the original work, found late |
| `same_class` | the same defect class at another place |
| `old_debt` | a defect that was there before this change |
| `reviewer_disagreement` | the reviewers disagreed |
| `packet_error` | the coordinator sent a wrong or incomplete packet |
| `no_verdict_rerun` | the last round gave no verdict |
| `final_approve` | nothing left to fix (needs verdict `approve`) |
| `other` | none of the above |

Avoidable causes: `fix_regression`, `same_class`, `packet_error`, `no_verdict_rerun`. A round is
avoidable when every row in it has an avoidable cause. One reviewer with `original_defect` makes
the round not avoidable.

A bad verdict, cause, round or count stops the command before it writes anything. A run note
from before the Cause column keeps its hand rows as they are: `run-round` adds `Cause` and `Note`
at the end of the table header and never changes, drops or moves a hand row. A hand row with no
cause counts as `unrecorded`, and never as avoidable.

`run-close` prints the rounds, the rows per cause, the avoidable rounds and the avoidable rows.
`lint` reports a row with an unknown cause or a bad round number. A run with round rows and no
cause gets a hint, not an error: old notes stay valid.

```
fo.py lessons run-round 2026-11-20-demo-cache --round 1 --reviewer codex:gpt-6.1-sol \
    --verdict request_changes --cause first_review --findings 3 --held 2 --refuted 1
fo.py lessons run-round 2026-11-20-demo-cache --round 2 --reviewer codex:gpt-6.1-sol \
    --verdict request_changes --cause fix_regression --findings 1 --held 1
fo.py lessons run-round 2026-11-20-demo-cache --round 3 --reviewer codex:gpt-6.1-sol \
    --verdict approve --cause final_approve --findings 0
fo.py lessons run-close 2026-11-20-demo-cache
```

```
2026-11-20-demo-cache closed
rounds: 3 (3 rows)
  first_review           1
  fix_regression         1
  final_approve          1
avoidable rounds: 1 of 3 (a round is avoidable when every row in it has cause fix_regression, same_class, packet_error or no_verdict_rerun)
avoidable rows: 1 of 3
```

For the week review, `rounds` reads every run note (no lock, no write). `--since` keeps the runs
whose id date is that day or later. `--json` prints the same counts as JSON.

```
fo.py lessons rounds --since 2026-11-13
```

```
rounds since 2026-11-13: 2 run notes, 6 rounds, 9 rows
rows per cause:
  first_review           2
  fix_regression         1
  original_defect        1
  same_class             1
  final_approve          1
  unrecorded             3
avoidable rounds: 1 of 6 (17%) (a round is avoidable when every row in it has cause fix_regression, same_class, packet_error or no_verdict_rerun)
avoidable rows: 2 of 9 (22%)
rounds with no recorded cause: 2 (never counted as avoidable)
runs with the most rounds:
  4  2026-11-18-demo-new (1 avoidable)
  2  2026-11-19-demo-old (0 avoidable)
```

Telemetry: schema 5 has no field for a round or a cause, and its `subcommand` list does not have
`run-round` or `rounds`. Their `fo_lessons` event has no `subcommand`. Nothing about a round is sent.

## Status (computed; never hand-edit it)

| Status | Meaning | Do |
|---|---|---|
| candidate | seen in 1 run | use it as a hint; look for a second run |
| confirmed | 2 or more distinct runs, fewer contradict it | apply it by default |
| disputed | at least as many runs contradict it as confirm it | re-check before use; narrow or retire it |
| retired | `retire` | kept for history; never recalled |

A run counts once, for its latest verdict on a lesson.

## Promote

A confirmed lesson that changes **which model** to use goes into your roster override
(`~/.config/frontier-orchestration/roster.json`): rewrite that model's description to say what it
finds, its hit rate and its sizing bias. A confirmed lesson that changes **how** to run goes into
your prompts and plans. Keep run narratives in the ledger, not in the skill.

## What never goes in the ledger

Project facts (they belong with the project), secrets, tokens, emails, customer content.
A lesson is about how to orchestrate models. No evidence, no lesson.
