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
                        --cause CAUSE [--findings N] [--held N] [--refuted N] \
                        [--introduced N --preexisting N] [--fix-design yes|no] [--note "..."] [--replace] \
                        [--over-cap "REASON"]
fo.py lessons run-close RUN
fo.py lessons rounds [--since YYYY-MM-DD] [--json]
fo.py lessons lint
```

Kinds: routing, reviewer-prior, review-loop, fix-design, verification, estimating, scheduling,
harness, release.

- `recall` without `--tags` prints confirmed lessons, then disputed ones (flagged "re-check");
  `--all` adds candidates. With `--tags` it includes matching candidates.
- `add` refuses a rule that looks like an existing one: reinforce that one instead.
- `add` refuses a kind outside the list, also with `--force`: `--force` skips only the look-alike check.
- Add lessons only with `add`. Do not write a lesson file by hand: a hand-written file skips the
  checks of `add`, and `lint` reports a bad kind. `reinforce`, `contradict` and `retire` keep the
  kind that a lesson has.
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
each round has one cause from a closed list.

`run-round` adds one row to the Rounds table of a run note: the round number, the reviewer (the
exact model id), the verdict, the cause, today's date, and optional findings, held, refuted,
introduced / pre-existing, fix design given and note. Call it once per reviewer, as the round
ends. Several reviewers in one round are several rows with the same round number.

Record round rows only with `run-round`. Do not add round rows by hand. To fill a cell later, or
to fix a row, run `run-round` again with `--replace`: the values you give replace the cells of
that reviewer's row in that round, and the other cells stay. A second row for the same round and
reviewer without `--replace` is refused, so a retry cannot count twice.

The round cap counts fix rounds: the earlier rounds of the run note with a request_changes row
or a held finding (a Held value above 0). An approve round with Held 0, such as one check per
round, never counts. The cap uses this count only when the run note proves it; else it counts
the round number. The run note proves the count for round N only when all of these are true:

- The note has exactly one `## Rounds` heading.
- No code fence (a line that starts with three or more backticks or tildes, after optional
  spaces) and no `<!--` comes before the end of the Rounds section. A table in a fence or in a
  comment is an example, not the table.
- The first line of the section that is not blank is the header that `run-round` writes, with all
  its columns, in its order. The next line is its separator.
- Each other line of the section, up to the last line that is not blank, is a full row of that
  table: it starts with `|` and has the same cell count. Round is a whole number of 1 or more,
  Verdict is `approve`, `request_changes` or `no_verdict`, and Held is empty or plain digits
  (of any length; `0`, `00` and `0000` are all 0).
- Each round 1 to N-1 has a row with the verdict `approve` or `request_changes`.
- Each `approve` row of those rounds has a Held number. An empty Held means "count not given",
  not 0. So pass `--held` on every approve row: the triaged `fix now` count, `--held 0` for a
  clean round.

When the note proves the count, the cap checks K, the fix-round count plus 1; else it checks
K = N. K is never above N, so the cap is never stricter than the round number alone. A missing
row of a second reviewer cannot be seen: this is a known limit. A note that does not prove the
count is not refused for that reason: the command prints one line on stderr that says why in a
few generic words, and the cap counts the round number. `lint`, `rounds` and `run-close` read old
and hand-made notes as before: a hand row with a verdict such as `Request changes` still counts
there, but it does not prove a count for the cap.

Round N is above the cap (`fo.py policy`; default 6, from `FO_PROFILE` or the `policy` section of
the config) when K is above the cap: with a proven count, when the fix rounds before it are at
the cap or more. It is refused with a `STOP:` message, then one sentence that names K, and the
round is not recorded. Such a refusal sends no telemetry event. `run-round` decides before the
ledger lock and again under it, and the decision under the lock wins; the stderr line about an
unproven count comes from that decision. It checks the ledger folder and the log only after
every refusal that depends only on the arguments and the note (the cap, an unneeded
`--over-cap`, the downgrade check below, and the row rules), so none of them sends an event; a
round that passes them and then finds a ledger that cannot be written is `ok=false`, as before.
A run note that does not exist is refused. A run note that cannot be read (also when it becomes
unreadable while `run-round` waits for the lock) proves nothing: the cap counts the round
number, and a round above the cap gets the `STOP:` refusal. Under the cap, `run-round` then
stops with the note error that it gave before the round cap counted fix rounds.
`fo.py review --run RUN --round N` uses the same K, but only as a snapshot: record every
reviewer row of a round with `run-round` before you start the next review. To record a round above the cap,
pass `--over-cap "REASON"`: the Note cell then starts with the marker `[fo:over-cap] REASON`. A
`--replace` of such a row does not need the reason again. The reason stays in the Note on every
later `--replace`, also when the cap is raised later; new `--note` text goes after it. Only
`--over-cap` writes the marker, and only the marker counts as a reason: a `--note` must not start
with `[fo:over-cap]`. Other text, such as a note `over cap: ...` written before the round cap
existed, is no reason: a `--replace` of that row above the cap needs `--over-cap`. A row with
the marker that is now under the cap (it was recorded when the cap counted every round) keeps
its marker, and a `--replace` of it needs no reason. `--over-cap` is refused when no check
needs it.

A `--replace` that changes a fix round into a round that is not one (for example
`request_changes` to `approve` with `--held 0`), while the note has a later round, lowers the
count of every later round. It needs a fresh `--over-cap "REASON"`: a marker that the row has
already does not authorize it. For this check, a row that is not surely a check round row (an
approve row with an empty Held, or a cell that cannot be read) counts as a fix row, before and
after the change. A Held cell of plain zeros is 0, so `00` to `0` changes nothing. A later
round is any line after the Rounds heading that starts with `|` (also after a blank line, other
text or another heading) and has digits above N in its first cell. A `--replace` of the highest
round is a correction: it gets only the ordinary cap check. The check runs under the ledger lock, on the whole round before and after the write,
and its refusal sends no event. A refused
round records nothing. A refused replacement records nothing; its check before the ledger lock
may read the existing run note. A refusal under the ledger lock (also a `--replace` with no row
to replace, or a second row) says "The round was not recorded.": the lock file or the activity
log can exist by then. `lint`
does not read the cap: an old note with rounds above the cap lints as before. `rounds` prints one
more line, `over the round cap 6 (profile frontier): 1 run, 2 rounds`, and its JSON has
`max_rounds`, `profile`, `runs_over_cap` and `rounds_over_cap`. It finds K of each round on the
whole run note, also the rows before `--since`, and then keeps only the rounds of the window.
It reads each note once, with the same proof as the cap: a note whose frontmatter cannot be read
proves nothing, so its rounds count by round number. It prints no line for a note that does not
prove the count.

The cause is what the round found:

| Cause | When |
|---|---|
| `first_review` | round 1 of the run, even when it approves |
| `fix_regression` | it found a new defect that the last fix made |
| `incomplete_fix` | it found the same defect at the same place: the last fix was not complete |
| `same_class` | it found the same defect class as an earlier round, at another place |
| `original_defect` | it found a real defect in the original work that was missed before |
| `old_debt` | it found a defect that was there before this change |
| `refuted_only` | it found nothing real: every finding was refuted (0 held) |
| `reviewer_disagreement` | an extra round only to settle a disagreement between reviewers |
| `packet_error` | it found that the coordinator sent a wrong or incomplete packet |
| `no_verdict` | this reviewer gave no verdict (failed, timeout, empty); verdict `no_verdict` only |
| `final_approve` | every reviewer approved and no fix followed: the last round |
| `other` | none of the above |

Rules (`run-round` refuses a row that breaks one; `lint` reports a hand edit that breaks one):

- The cause belongs to the round. Every row of a round has the same cause, also the row of a
  reviewer that approves in a round that is not the last. `--replace` with a new cause changes
  every row of the round.
- When a round found more than one kind of defect, and one kind is not avoidable, use that one.
- Round 1 is always `first_review`, and `first_review` is only for round 1.
- A reviewer that gives no verdict gets a row with verdict `no_verdict` and cause `no_verdict`.
  Run it again on the same commit with the same round number; that row gets the round cause.
  Every other new review is a new round.
- `final_approve`: every row of the round approves and no round follows it. When an approve
  round finds defects that you then fix, use the cause of those defects.
- `refuted_only`: no row of the round has a held finding.

When triage gives any `fix now` item, record the round with --held above 0, whatever the
verdict: triage can give a `fix now` item under `approve`, and the round is then a fix round for
the round cap. A clean fix round (`fo.py review --scope fix`), in which every reviewer approves
and triage gives no `fix now` item, while a final full-scope round still follows, gets verdict
`approve` and cause `other`, with `--held 0`. `final_approve` is only for the round that closes
the gate: `run-round` refuses every round after a `final_approve` round.

Avoidable causes: `fix_regression`, `incomplete_fix`, `same_class`, `packet_error`, `no_verdict`.
A round is avoidable when its cause is one of them. A round with only `no_verdict` rows has cause
`no_verdict`.

A bad verdict, cause, round or count stops the command before it writes anything. A run note
from before these columns keeps its hand rows as they are: `run-round` adds the missing columns
(`Cause`, `Date`, `Note`) at the end of the table header and never changes, drops or moves a
hand row, except the one row that `--replace` names. A hand row with no cause counts as
`unrecorded`. A hand row next to a `run-round` row of the same round and reviewer is not counted.

`run-close` prints the rounds per cause and the avoidable shares. A share counts recorded rounds
and rows only: a round with no cause could be avoidable or not, so it is in neither side, and
the output says how many were left out. `lint` reports a row with an unknown cause, verdict or
round, a bad date, a broken rule, two rows of one reviewer in one round, a round with two
causes, and a round after a `final_approve` round. A run with round rows and no cause gets a
hint, not an error: old notes stay valid.

```
fo.py lessons run-round 2026-11-20-demo-cache --round 1 --reviewer codex:gpt-6.1-sol \
    --verdict request_changes --cause first_review --findings 3 --held 2 --refuted 1 \
    --introduced 2 --preexisting 0 --fix-design yes
fo.py lessons run-round 2026-11-20-demo-cache --round 2 --reviewer codex:gpt-6.1-sol \
    --verdict request_changes --cause fix_regression --findings 1 --held 1 \
    --introduced 1 --preexisting 0 --fix-design yes
fo.py lessons run-round 2026-11-20-demo-cache --round 3 --reviewer codex:gpt-6.1-sol \
    --verdict approve --cause final_approve --findings 0 --held 0
fo.py lessons run-close 2026-11-20-demo-cache
```

```
2026-11-20-demo-cache closed
rounds: 3 (3 rows)
  first_review           1
  fix_regression         1
  final_approve          1
avoidable rounds: 1 of 3 recorded (33%)
avoidable rows: 1 of 3 recorded (33%)
rule: a round is avoidable when its cause is fix_regression, incomplete_fix, same_class, packet_error or no_verdict
```

For the week review, `rounds` reads every run note (no lock, no write). With `--since`, a round
counts when the newest `Date` of its rows is that day or later. A round with no date (hand rows)
counts by the date in its run id. So a run that started before the window still counts for the
rounds it had in the window. `--json` prints the same counts as JSON, with
`avoidable_round_share` and `avoidable_row_share` over the recorded rounds and rows.

```
fo.py lessons rounds --since 2026-11-13
```

```
rounds since 2026-11-13: 3 run notes, 8 rounds, 12 rows
rounds per cause:
  first_review           2
  fix_regression         1
  same_class             1
  final_approve          2
  unrecorded             2
avoidable rounds: 2 of 6 recorded (33%); 2 rounds with no cause not counted
avoidable rows: 4 of 10 recorded (40%); 2 rows with no cause not counted
rule: a round is avoidable when its cause is fix_regression, incomplete_fix, same_class, packet_error or no_verdict
verdicts (recorded rows): approve 5, request_changes 4, no_verdict 1
per reviewer (recorded rows):
  codex:gpt-6.1-sol: 6 rows (2 avoidable); findings 7, held 6, refuted 1 (14%); approve 2, request_changes 4, no_verdict 0
  gemini-3-pro: 4 rows (2 avoidable); findings 1, held 0, refuted 1 (100%); approve 3, request_changes 0, no_verdict 1
runs with the most rounds:
  3  2026-11-18-demo-new (1 avoidable)
  3  2026-11-20-demo-cache (1 avoidable)
  2  2026-11-19-demo-old (0 avoidable)
```

The refuted share is refuted / (held + refuted). Rows with no count add 0.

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
