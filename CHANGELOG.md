# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.2] - 2026-12-16

### Added

- Roster: `gpt-6.3-astra` (Codex, released 2026-12-11, the Codex default model since codex CLI
  0.177.3), `gemini-4-neon` (released 2026-11-18, the agy default on Pro and Ultra plans) and
  `gemini-4-carbon` (released 2026-11-10), all tier `frontier`. The router can pick them when a
  task lists them as candidates, and `fo.py refresh` no longer reports them as drift. None has a
  measured review prior: their descriptions say so. A one-line ask to each through `fo.py ask`
  returned status `ok` on 2026-12-16, with codex CLI 0.178.0-alpha.5 and 0.178.0 and with agy
  1.5.31 and 1.5.32.

### Changed

- Roster `checked` is 2026-12-16. Descriptions that became false are corrected: `gpt-6.2-astra`
  is no longer the newest Astra; `gpt-6.1-sol` and `gpt-6-astra` no longer say that the 6.2
  models are not measured (each has one seeded-defect run); `gpt-5.6-sol` and `gpt-5.6-terra`
  are legacy (Codex took them off its model picker on 2026-12-02).
- `gemini-4-argon` is marked retired: Google shut it down on the Gemini API on 2026-12-15, and an
  ask through agy 1.5.31 or 1.5.32 fails. `gemini-3.8-flash` is marked as not offered by agy
  outside Enterprise plans; Gemini CLI still offers it. Both stay in the roster, and the aliases `argon`,
  `top` and `flash` do not move, so specs, overrides and the shipped eval tasks keep working and
  eval results stay comparable with 0.2.1. To use a new Gemini model, name its full id.
- The aliases `sol` and `astra` stay on `gpt-6.1-sol` and `gpt-6-astra`, the models with the most
  measured runs.
- Not added: the agy ids `gemini-pro-orchestrator`, `gemini-pro-orchestrator-neon` and
  `gemini-pro-orchestrator-argon`. Each is a two-model agent mode (one model plans, one edits and
  runs tests) whose effort cannot be set, not one model for a read-only ask. `fo.py refresh` still
  lists them as drift.
- Collector: `versions.json` lists `0.2.0`, `0.2.1` and `0.2.2` (`0.1.1` is dropped, `0.2.2` is
  added), so a `0.1.1` client is now stored as `other`. `RELEASES` in `fo_telemetry.py` adds
  `0.2.2`.

### Fixed

- `fo.py refresh --upgrade` updated a Homebrew cask install of codex with `codex update`, which
  fails with "Could not detect the Codex installation method". When the codex binary is inside a
  Homebrew `Caskroom`, refresh now runs `brew upgrade --cask codex` with the brew of the same
  prefix (or the brew on `PATH`), and reports `managed by Homebrew: brew not found` when there is
  none. A codex in an `.app` bundle is still not updated.

## [0.2.1] - 2026-12-07

### Changed

- README: four animated scenes (route and review, install, review loop, measured results) in
  `assets/readme/`, shown through `<img>`. CSS animation only, no script and no external file; a
  reader with reduced motion sees a still frame.
- Collector: `versions.json` lists `0.1.1`, `0.2.0` and `0.2.1` (`0.1.0` is dropped, `0.2.1` is
  added), so a `0.1.0` client is now stored as `other`. `RELEASES` in `fo_telemetry.py` adds
  `0.2.1`.

## [0.2.0] - 2026-12-03

### Added

- Claude Code plugin options: the review profile, the round cap and the fix floor in `/plugin`,
  then **Installed**, then frontier-orchestration, then **Configure options** (`userConfig` in
  `.claude-plugin/plugin.json`; the plugin now needs Claude Code 2.1.271 or later, because the
  manifest has pickers, and `claude plugin configure` needs 2.1.285 or later). A `SessionStart`
  hook (`hooks/hooks.json`, `hooks/session_env.py`) copies them into the environment of that one
  session as `FO_PLUGIN_PROFILE`, `FO_PLUGIN_MAX_ROUNDS` and `FO_PLUGIN_FIX_FLOOR`. The hook
  command first sets the three to empty with the shell alone, so a start without `python3` leaves
  them unset in the environment file of that start. A value with other characters is written as `invalid`. A
  value applies from the next new session. A resumed session can keep the earlier value (measured
  with Claude Code 2.1.333: after a change, a resumed session still had the old round cap); `fo.py
  policy` shows the value in effect. No file is written, and nothing is sent.
  `fo_policy.resolve` reads them with the validators of the config keys, with no trimming. Order:
  `--profile`, `FO_PROFILE`, the plugin option, the config, the default for the profile; the
  plugin option, the config, the profile value for the round cap and the fix floor. A value that
  is not valid stops the command with a config error, as a bad `FO_PROFILE` does. `fo.py policy`,
  `doctor`, `route`, `triage` and the setup summary name the source `plugin option`. With a plugin
  variable set, the setup summary shows the values that later commands use. Other hosts and a
  plain terminal do not change.
- Review profiles: `cheap`, `fast` and `frontier` (the default). One fixed table of knobs in
  `scripts/fo_policy.py`: the highest model tier below and above 0.50 stakes, the reviewer count
  for a `two` decision, the effort cap, the review timeout, the round cap (`max_rounds`) and the
  fix floor. Set a profile with `--profile`, `FO_PROFILE` or the new `policy` section of the
  config (`policy.profile`, `policy.max_rounds` 1 to 50, `policy.fix_floor`, `policy.fix_order`).
  The values are design defaults, not measured results.
- `fo.py policy [--profile P] [--json]`: read only. Prints the policy in effect, where the
  profile came from (flag, env, config or default), every knob, the round cap and the fix rule.
- `fo.py route --profile P`: caps the model tier after the independence filter and caps the
  effort. A cap never leaves a task with no candidate, and it never relaxes the independence
  rule, REJECT or ESCALATE: the decision without the cap is the floor. The tier cap reads a
  model name with the same rule as the rest of the route (the roster id or an alias). Any other
  name, also an exact id such as `claude-opus-5-5`, has unknown tier and counts as above the cap.
  One request: with `cheap` or `fast` it also asks, per task, the choice over each capped set of
  candidates (up to two more questions per task), and the stakes answer selects the choice answer
  that counts. No second request and no added round trip. With `frontier` the request is the
  request of today. A pick outside the candidates is a REJECT as today; for any other task every
  capped answer that the request asked must be in the reply, or the route fails (exit 1). The
  JSON of each decision gains `profile`, `tier_cap`, `reviewers`, `max_rounds` and `fix_floor`;
  the text output ends with one `policy:` line.
- `fo.py review --profile P --round N --over-cap REASON --labels|--no-labels`: the profile sets the
  default timeout and effort; a round above the cap stops before any reviewer starts; at the cap
  one line says that it is the last round and names the severities that reopen the gate.
- `fo.py triage FILE [FILE ...] [--round N] [--profile P] [--json]`: read only, no network. Parses
  only exact label lines of reviewer answers (`FINDING | ...` with five parts and
  `VERDICT | approve` or `VERDICT | request_changes`, plain, after only the white space at the
  ends is removed; the lines are those of `str.splitlines()`; the location is exact text with one
  or more digits after the colon), merges the same `file:line` and origin, and prints `fix now`, `owner
  decision` (pre-existing blocker or high) and `deferred`. A pre-existing finding is never in
  `fix now`. Any other line with FINDING or VERDICT in upper case is label-like: it gives one
  unlabelled `fix now` item per answer and the verdict `request_changes`. Prose is never parsed.
  An answer with the verdict `request_changes` (also one with no VERDICT line) always gives at
  least one `fix now` item.
- `fo.py lessons run-round --over-cap REASON` (the Note starts with the marker `[fo:over-cap]`;
  only that marker counts as a reason, and it stays on every later `--replace`), and one
  `over the round cap` line in
  `fo.py lessons rounds` (JSON: `max_rounds`, `profile`, `runs_over_cap`, `rounds_over_cap`).
- `fo.py setup --profile P --max-rounds N --fix-floor F` (optional, never a question), one profile
  select in `fo.py install`, and one policy line in `fo.py doctor`.
- `fo.py config set SECTION null` is refused: it wrote a file that no command could read.
- One rule for a flag value in `route`, `review`, `policy`, `triage`, `setup` and
  `lessons run-round`: `--flag=value` is read as `--flag value`; a flag given twice, a blank value,
  a value that starts with `--`, and a bare `--` are refused. So `lessons run-round --note " "` is
  refused now (it cleared the Note before).
- No telemetry change: `policy` and `triage` send nothing, and no event gains a field. The
  profile, the round number, the cap and the triage counts are candidates for schema 6 only.
- `fo.py lessons run-round RUN --round N --reviewer ID --verdict <approve|request_changes|no_verdict>
  --cause CAUSE [--findings N] [--held N] [--refuted N] [--introduced N --preexisting N]
  [--fix-design yes|no] [--note TEXT] [--replace]`: adds one row per reviewer per round, with
  today's date, to the Rounds table of a run note. The cause is what the round found, from a
  closed list: `first_review`, `fix_regression`, `incomplete_fix`, `same_class`,
  `original_defect`, `old_debt`, `refuted_only`, `reviewer_disagreement`, `packet_error`,
  `no_verdict`, `final_approve`, `other`. Every row of a round has the same cause. Round 1 is
  always `first_review`. `no_verdict` goes only on a row with verdict `no_verdict`, and the rerun
  keeps the round number. `final_approve` needs every row of the round to approve and no later
  round. `refuted_only` needs 0 held. A second row for the same round and reviewer is refused;
  `--replace` changes that row (and, with a new cause, every row of the round). A bad value
  stops the command before it writes. New run notes have `Cause`, `Date` and `Note` columns. In
  an older note, `run-round` adds the missing columns at the end of the header and keeps every
  hand row as it is.
- `fo.py lessons run-close` prints the rounds per cause, "avoidable rounds: N of M recorded" and
  "avoidable rows: N of M recorded". A round is avoidable when its cause is `fix_regression`,
  `incomplete_fix`, `same_class`, `packet_error` or `no_verdict`. Rounds and rows with no cause
  are left out of both sides of a share, and the output says how many.
- `fo.py lessons rounds [--since YYYY-MM-DD] [--json]`: read only. The week review: rounds per
  cause, the avoidable shares over recorded rounds, the verdicts, the rows, avoidable rows,
  findings, held, refuted and refuted share per reviewer, and the runs with the most rounds.
  With `--since`, a round counts by the newest `Date` of its rows, else by the date in its run id.
  A hand row next to a `run-round` row of the same round and reviewer is not counted.
- `fo.py lessons lint` reports a round row with an unknown cause, verdict or round, a bad date,
  a broken cause rule, two rows of one reviewer in one round, a round with two causes, and a
  round after a `final_approve` round. A run with round rows and no cause gets a hint, not an
  error.
- Docs: `SKILL.md` (ship-gate loop and learning loop: record every round with `run-round`; sweep
  for the same defect class before a new round), `references/ledger.md` and
  `references/pipeline.md`.
- Telemetry: no new field. Schema 5 does not list `run-round` or `rounds`, so their `fo_lessons`
  event has no `subcommand`. To count them, a later schema must add both to the `subcommand`
  list.

- `fo.py plan <tasks.json> [--json]`: checks a task graph with no network and prints waves. The
  tasks in one wave can run at the same time, and a wave has at most one `heavy` task. New
  optional task fields: `kind` (`produce`, `validate`, `review`, `integrate`), `depends_on`,
  `writes` (repo-relative path globs), `verify` (the command that proves the task is done) and
  `heavy` (a simulator or cold-build lane). `plan` refuses, with `problem:` lines and exit 1, a
  cycle, an unknown dependency, two tasks whose `writes` overlap with no dependency between
  them, a `produce` task with `writes` and no `verify`, a `review` task with no `depends_on`, and
  two or more writer tasks with no `integrate` task that depends on all of them.
  `fo.py route --check tasks.json` runs the same graph checks. A task file with none of the new
  fields works as before.
- `fo.py route`: every decision has two more fields. `review` is `tests` (stakes below 0.50 and
  `verifiable_by_code` is FULLY: a code check, no model review), `one` (stakes below 0.50
  otherwise: one different-vendor reviewer) or `two` (stakes 0.50 or above: the ship gate with
  two blind different-vendor reviewers). `effort` is `low` when stakes are below 0.50, else
  `high`. Both are null on a REJECT. The thresholds reuse the gate's stakes floor and are not
  measured.
- `fo.py review --reviewers ... --prompt-file F --cwd DIR`: runs 1 to 4 blind read-only reviewers
  at the same time on the same prompt. It prints one line per reviewer with its status, then the
  wall-clock seconds and the sum. It exits 0 only when every reviewer has status `ok`; any other
  status is no verdict.
- `fo.py lessons run-time RUN --stage <write|check|review|verify|fix|integrate|wait|other>
  --seconds N [--note TEXT]`: adds one row to the `## Timing` table of a run note.
  `fo.py lessons run-close` then prints the time per stage and the slowest stage.
- Docs: a new `SKILL.md` section, "Throughput: more tasks in less time" (§9; the learning loop is
  now §10). A third pipeline in `references/pipeline.md`, the parallel feature graph, with its
  rules. The new commands in `README.md`, `llms.txt` and `docs/`. No speed gain is measured yet.
- Telemetry: two new events, `fo_plan` (`plan_refusal`, `n_tasks`, `n_waves`, `n_widest`) and
  `fo_review` (`duration`, `n_reviewers`, `n_no_verdict`, `review_claude`, `review_codex`,
  `review_gemini`). New closed fields on `fo_route` (`n_tasks`, `n_escalate`, `n_reject`,
  `n_review_tests`, `n_review_one`, `n_review_two`), `fo_lessons` (`stage`, `slowest_stage`,
  `recorded_time`, `n_recalled`) and `fo_ask` (`ask_tier`). PRIVACY.md lists every field and value.

### Changed

- `fo.py lessons run-round` refuses a round above the round cap (default 6, profile `frontier`)
  unless `--over-cap "REASON"` is given. Notes that already have such rounds still read and lint
  as before.
- `fo.py review` adds the finding label block to every reviewer prompt by default. `--no-labels`
  sends the prompt unchanged.
- The loop protocol. `fo.py review` adds only fixed blocks, in one order: the packet, the known
  residue, the fix scope, a severity scale and the label block. `--labels` (the default) now also
  adds the severity scale before the label block. `--scope full|fix` (default `full`, which adds
  nothing): `fix` adds a block that limits the review to the fix diff and the closure list. In
  that block the closure rule comes first: an open closure item comes back as introduced, with
  the severity written in its entry, also when the residue names it. A defect that relaxes a
  safety rule of the packet is introduced at any place. `--residue FILE` adds the file (UTF-8, at
  most 8192 bytes, no NUL byte, no line with FINDING or VERDICT in upper case) as known residue
  that is out of scope; the safety rules still come first, but in a full-scope round the label
  block alone decides the origin. `--no-labels` with `--residue` or `--scope fix` is refused. No
  new command, config key or telemetry field.
- The recipe in SKILL.md section 8, `references/pipeline.md` and the README quick-start: an
  optional design pass on the spec before the build (only for a change that touches a safety rule
  or a route with reviewers, never for a route that gives `review=tests`), one feature per gate,
  round 1 at full scope, at most one `--scope fix` round with one reviewer after each fix, and a
  final full-scope round on the final commit, which is the only round that closes the gate. Each
  closure entry starts with its earlier severity, and the closure and backlog lists never hold
  FINDING or VERDICT in upper case. The run note is opened before the first review, every reviewer
  row is recorded right after triage, `--held` on a row is the number of that reviewer's findings
  that held (0 for a reviewer that found nothing), never the round total, and every example that
  records an approve row passes `--held`. Findings outside the fix that triage gives as `deferred`
  or `owner decision` go to the backlog; in a `--scope fix` round, an open closure item and a
  protected defect come back as introduced (`fix now` at or above the fix floor). A `--scope fix` round starts only
  while the round number is below the cap, so the round at the cap is a full-scope round. The
  round cap counts review rounds, as before: a verification run of many approve-only checks passes
  `--over-cap "verification checks, no fix"` above the cap.
- "Agile rounds" in SKILL.md section 8 and `references/pipeline.md` (docs only, design defaults
  from one run): route the fix check on the real fix diff; skip the optional fix-scoped round when
  the fix adds a mechanism or touches a safety rule; a fix-scoped approve is a closure check, never
  a gate; after two rounds with the same defect class in one mechanism, no patch round: replace or
  remove the mechanism. One loop budget: after each fix at most one `--scope fix` round, then a
  full-scope round; when a full-scope round after a fix still gives `fix now` items, one more fix
  and one more full-scope round at most, then the STOP choices. The round cap still wins.
- `/frontier-orchestration:setup` offers one optional question after the required answers: the
  review profile (`cheap`, `fast` or `frontier`, the default on a new install). Each option line
  states the profile row, also the reviewer count and the effort at stakes 0.80 and above. A
  skipped question keeps the profile that is already set.
- `fo.py review` with more reviewers than the profile asks for prints one advice line on stderr.
  Every listed reviewer still runs.
- A clarification in `references/ledger.md`: add lessons only with `lessons add`, which refuses a
  kind outside the list, also with `--force`. `lint` reports a bad kind in a hand-written file.
  `lessons add --help` lists the kinds. No code check changed.
- Telemetry schema 5 (was 4). Every sent property is now a closed list: a name from a fixed list, a
  range or true or false. A count of 0, 1 or 2 may be sent as it is; a larger count only as a range.
  - Removed: `os`, `arch`, `mode`, `judge`, `via_claude`, `via_codex`, `via_gemini`, `tasks`,
    `acted`, `escalated`, `rejected`, `vendors_reachable`, `independent_review_possible` and
    `lessons_shown`. The events `fo_config` and `fo_telemetry` are no longer on the allowlist.
  - `fo_setup` alone has `platform` (operating system and processor in one value), `python` (three
    ranges) and `jev_backend`, and a new `vendors` field. `fo_doctor`, `fo_providers` and
    `fo_refresh` send only `fo_version`, `host` and `ok`.
  - `fo_version` is a release that the build lists, or `other`. `host` is on every event. The
    `timestamp` is cut to the start of the UTC day. `duration` has `1to5m`, `5to15m` and `gt15m`
    in place of `gt60s`. The lessons `subcommand` has `run-time` and no longer has `none`.
  - The collector keeps schema 5 field values per UTC ISO week (the event count stays per day). It
    accepts schema 4 until 2027-05-31.
  - The new schema turns telemetry off for everyone who opted in. Run `fo.py telemetry on` to opt
    in again.
- Telemetry: `fo_setup` is sent only when its values other than `host` and `fo_version` differ from
  the last setup that the collector accepted. A new version or a new agent host alone sends no
  `fo_setup`. The sender writes `telemetry-setup.json` in the state folder only after the collector
  answers with success, so a failed send is sent again by the next `setup` or `install`.
- Telemetry: a command that stops on bad input sends nothing, for every command. `fo.py lessons`
  no longer sends an `ok=false` event when it refuses its input. `fo.py review` runs its reviewers
  with telemetry off, so one review is one `fo_review` event and no `fo_ask` events.
- `fo.py ask` refuses an `--out` path that cannot be used before the CLI starts, and exits 3 (was
  status `failed`, exit 1). `fo.py review` refuses an `--out-dir` that you cannot write or that
  cannot be made (was a crash or a `failed` reviewer). Neither sends a telemetry event.

### Fixed

- Telemetry: `ask_tier` also matches the full model id of a roster entry (`exact`, for example
  `claude-opus-5-5`), for that vendor only. Before, such a model was sent as `other`.
- Telemetry: `error_kind` is `config` when a local setting stops a Jev request before it is sent
  (Jev is off, a URL that is refused, no key, a key file that cannot be used, a bad timeout). Before,
  it was `jev_network`. A reply that is not a Jev reply is `jev_other`.
- Collector: a week counter is deleted only when the last day of its week is 365 days old, so it
  is kept up to 371 days and no event in it is deleted before it is 365 days old. `/api/stats`
  with `days=365` never covers a deleted week.
- Dashboard: the weekly "By command" section shows when the day window has no event but the
  weekly counters have rows. The "Fields" heading is hidden when it has no field to show.

## [0.1.1] - 2026-11-17

### Added

- Roster: `gpt-6.2-sol` and `gpt-6.2-astra`, the two new models in the Codex catalogue (first
  seen 2026-11-17). The router can pick them when a task lists them as candidates, and
  `fo.py refresh` no longer reports them as drift.
- Evidence: a blind review run of both new models beside `gpt-6.1-sol` and `gpt-6-astra`, on one
  file with 10 seeded defects and 4 correct-code traps, through `fo.py ask codex`. Both new models
  found 10 of 10 and flagged no trap. The result and its limits are in
  `references/evidence.md` and in the roster descriptions.

### Changed

- The aliases `sol` and `astra` stay on `gpt-6.1-sol` and `gpt-6-astra`: one run on one file does
  not show that the new models review better. To use a new model, name its full id.
- The shipped eval tasks are unchanged, so eval results stay comparable with 0.1.0.

## [0.1.0] - 2026-11-17

First public release.

### Security

- Release gate: `--allow-email ADDRESS` (repeatable) lets the owner publish under one chosen
  address. It allows that address only as an author, committer or tagger email, as an exact
  match that ignores ASCII case only. A non-ASCII identity email never matches, so a look-alike
  such as the Kelvin sign, which `str.lower()` maps to `k`, is not folded into a match. A value
  with a wildcard, whitespace or more than one `@` is refused (exit 2). The address in a message
  or a file still fails. Without the option the rule is unchanged.
- Release gate: the checker now has two layers, and only the first is keyed by a blob id.
  `blob_facts` holds what the bytes alone show (content findings, NUL bytes, format by magic
  bytes, archive magic, LFS pointer shape, embedded base64 payload) and is computed once per blob.
  `entry_findings` holds every rule that reads a path, an extension or a mode (review list,
  embedded data, archive by name, `--allow-archive`, LFS pointer and archive only for a regular
  file, submodule, deny list file, `ALLOW`, path findings) and runs for every tree entry of every
  commit. Before, the review reason and the content findings were computed only for the first
  path that held a blob, so `fixtures/example.txt` hid an identical `preview.html` with embedded
  base64 data, and a second file with the same secret was not named. Each line is now printed
  once per path, at the first commit that has it. A table test checks, for every path or mode
  rule, that an entry that shares its bytes gets the result it gets alone. New tests also cover
  every listed format and archive name or magic, remote-tracking branch names, refs through a
  tag, Greek look-alikes, and that a committed deny list's content is not scanned.
- Release gate: the "binary files, review by eye" list no longer depends on NUL bytes. A file is
  listed, with the reason, when its magic bytes or its extension show a format the gate cannot
  read as text (PDF, PostScript, images, fonts, audio, video, SQLite, pickle, compiled objects),
  and an .svg, .html or .md file with a `data:...;base64,` payload of 200 characters or more is
  listed as embedded data. Before, a PDF with compressed text had no NUL bytes, so it had no
  finding and was not listed. Office files are zip archives and fail closed (test added). Listed
  files still do not fail the gate. The shipped-file privacy test uses the same rule.
- Collector: `POST /api/e` accepts only `Content-Type: application/json` (415 otherwise). A web
  page could before make every visitor's browser send a forged event from its own IP with a
  cross-site `text/plain` POST, which needs no CORS preflight. Every client version sends
  `application/json`.
- Collector: each (day, field) keeps at most 100 distinct values, plus one `(overflow)` row; a new
  value after that is counted under `(overflow)`. Before, made-up `fo_version`, `python` or integer
  values added a new row for each event, so the table could grow without limit. The limit holds
  under concurrency: the event's transaction takes an advisory lock per (day, field), in sorted
  order, before a READ COMMITTED count. Before this, 32 concurrent events at 99 values could all
  add a row. A real-PostgreSQL test sends 64 concurrent new values and gets exactly 100 plus
  `(overflow)`; another shows the hourly budget admits exactly the rest of the hour under 64
  concurrent events.
- Release gate (`scripts/prepublish_check.py`): it checks every path of every reachable commit
  (both sides of a rename, deleted files), not one path per distinct content; it scans content as
  bytes (UTF-8, Latin-1, a declared commit encoding, UTF-16/32 for files with NUL bytes or a BOM),
  so one byte that is not UTF-8 no longer skips a whole file; and it lists binary files for review
  by eye. It also checks tag names, notes refs, the tagger of a merged tag (mergetag), upper-case
  email addresses, and deny-listed words in any case or Unicode variant. It fails on a submodule,
  a Git LFS pointer and an identity line it cannot read, and stops (exit 2) on a shallow clone, a
  grafts file or a missing object. It ignores replace refs and never fetches a missing object.
  The email pattern no longer takes quadratic time on a long run of letters: before, a 3 MB text
  file kept the gate busy for more than 60 seconds. The shipped-file privacy test uses the same
  byte scanner and fails on a file it cannot read.
- `tests/e2e/smoke.sh` runs under `tests/e2e/supervise.py`, which owns a loopback 503 server for
  the whole run, points the installer's OpenJev check and telemetry at it, and removes inherited
  `FO_*` and proxy variables. Before, the installer step could contact a real OpenJev on
  127.0.0.1:8080. The entry point now always starts the supervisor: before, a parent shell that
  exported `FO_SMOKE_SUPERVISOR_PID=$$` and its own `FO_OPENJEV_URL` skipped supervision, and the
  run sent its decision-engine request to that server. The supervisor runs
  `tests/e2e/smoke_body.sh` from a fixed path; the body refuses to run unless the server at
  `FO_OPENJEV_URL` echoes a one-time token that the supervisor gave it on a pipe, and it removes
  `FO_*` and proxy variables and sets the engine and telemetry off itself.
- Release gate: rules that depend on a tree entry are checked for every entry. Before, when a
  symlink and a regular file had the same bytes, the first one decided for both, so a symlink
  could hide a Git LFS pointer in a regular file.
- Release gate: the name of every ref it walks (branches, tags, notes refs, remote-tracking
  branches and other refs that point into the history) is scanned and reported, with the name
  withheld. Before, a sensitive notes ref name only changed the label and was never reported, and
  branch names were not checked.
- Release gate: deny-listed words are compared after every mark (Mn, Mc, Me), format character and
  default-ignorable code point is removed. Before, a mark of combining class 0 (U+034F, U+FE0F, a
  variation selector supplement character, a spacing mark), an enclosing mark or a Hangul filler
  inside a word hid it.
- Release gate: an archive (`.zip`, `.gz`, `.tar`, `.tgz`, `.7z` and others, by name or by its
  first bytes) fails the gate until you pass its path with `--allow-archive`, because the gate
  cannot read compressed content. A partial clone stops the gate (exit 2). CONTRIBUTING.md now
  lists the known limits: known patterns only, the ALLOW files, compressed content, and one ref.
- Plain HTTP and loopback requests never go through a proxy. Before, with `http_proxy` or
  `all_proxy` set, a request to a local OpenJev at `http://127.0.0.1:8080` passed the transport
  check but sent the prompt (and any key) through the remote proxy in plaintext. This covers the
  engine client, the installer's OpenJev check and the telemetry sender. HTTPS to another host
  still uses the proxy from the environment.
- The installer's OpenJev check refuses redirects, like the engine client. Before, an
  `FO_OPENJEV_URL` on HTTPS could redirect the check to plain HTTP on another host.
- An engine URL with a user name or password, bad brackets or a bad port is refused with a clear
  message. A malformed `FO_OPENJEV_URL` (for example `http://[`) is ignored with a warning;
  before, it crashed the installer.
- Collector: every function answers only on its exact path (`/api/e`, `/api/stats`,
  `/api/prune`); aliases such as `/api/e/` or `/api/e.js` are 404, so a firewall rule on the exact
  path covers every request.
- Collector: `POST /api/e` refuses a `Content-Length` over 8192 with 413 before it reads the
  body. After a budget 429, an instance answers 429 for the rest of that UTC hour without a
  database call (never after a 503). Every function has `maxDuration` 10 s.

### Changed

- Path settings (`ledger.path`, `ledger.log`, `FO_LEDGER`, `FO_LEDGER_LOG`, `FO_VAULT`, the
  installer answer, `setup --ledger`, `config set`) have one normal form: spaces around the value
  are removed before it is checked, saved and used. Before, `" ~/notes"` passed the check and then
  made a folder under the current folder.
- `fo.py config set` takes several `KEY VALUE` pairs and checks the result once, so two keys that
  are only valid together (a relative `ledger.path` and `ledger.log`) can be fixed in one call.
- Bad input never shows a Python traceback. `route` prints `route failed: cannot read <path>:
  <reason>` for a missing file, bad JSON, non-UTF-8 text or a JSON list. A config file with a
  section of the wrong shape is a `config error`. `ask` checks `--cwd`, `--prompt-file` and
  `--timeout` before it starts the vendor CLI. Any other error prints one line; `FO_DEBUG=1`
  shows the traceback.
- Hints from the installer, `setup`, `doctor` and the telemetry status print the full runnable
  command (`python3 -I <path>/fo.py ...`). The docs define `fo.py` as that command.
- `doctor` before any setup says `setup has not run yet` and names the command, instead of a bare
  key failure. It still exits 1.
- `providers` and `doctor --live` use one sign-in check: Claude reached through the host is shown
  as `host session, assumed signed in` in both.
- `fo.py lessons <subcommand> --help` shows that subcommand's own flags.
- `eval` shows no host when the engine is off.
- A missing engine key names the ways that work on this platform (on Linux: `fo.py install`, a key
  file with mode 600 and `jev.api_key_file`, or the environment variable). The Python 3.10 hint
  shows uv first, then Homebrew on macOS or the distribution's package manager on Linux. The
  README says that self-hosted OpenJev on Linux needs an NVIDIA GPU and Docker.
- Collector: `GET /api/stats` adds `budget` (admitted events per UTC hour for the last 48 hours,
  the limit, and saturated hours); the dashboard shows a "Write budget (last 48 h)" section.
- PRIVACY.md lists exactly the commands and events that send telemetry, and says that the
  counters are unauthenticated, so the numbers are approximate upper bounds.
- CI runs every test job on each push and pull request (no repository-variable gate), plus a Linux
  end-to-end smoke run (`tests/e2e/smoke.sh`), the collector tests and the installer prototype
  tests on Node 22.
- Tests: the OpenJev check and the telemetry sink go to a loopback server that the test process
  owns for its whole run, not to port 9.

- `fo.py route` now labels a REJECT as `REJECTED (pick is not an allowed candidate)`. Before, the
  label named the independence rule, but a REJECT also happens on a task with no independence
  rule (a pick outside `candidates`, or from a vendor that is not enabled). The `fo.py --help`
  exit-code line says the same.
- README follows the common skill-repository layout: install per host, first run, measured
  results with their limits, update and uninstall. A social preview image is in `docs/assets/`.
- The `SKILL.md` description is in the third person.

### Added

- `scripts/prepublish_check.py`: a release gate that reads the whole git history. It fails on an
  author, committer or tagger email that is not a noreply address, a `Claude-Session` trailer, or
  a deny-listed word or secret pattern in any commit message or any file version, and on a
  committed `.privacy-denylist`. A history that fails must not be published; publish a
  single-commit snapshot. `SECRET_PATTERNS` and `ALLOW` now live in it.

- `npm/`: a one-command installer prototype (`"private": true`, not published). It copies the
  plugin to a stable folder and registers it with Claude Code, Codex, Antigravity and the shared
  skills folder. It records each host step, runs one install or uninstall at a time (lock file),
  and deletes only folders that carry its ownership marker.
- `docs/` guides (install, how it works, cost, eval, providers, telemetry, troubleshooting) and
  `llms.txt`, a map of the repository for LLMs.
- CI on GitHub-hosted macOS and Ubuntu runners, with a gate job that fails the run unless the
  test job passed.
- `AGENTS.md`, issue templates and a pull request template.
- `CONTRIBUTING.md` states exactly what the tests mock and what runs against real local servers.
- The version test also checks `npm/package.json`.
- `FO_OPENJEV_URL`: where `fo.py install` looks for OpenJev on this machine (default
  `http://127.0.0.1:8080`). `https://`, or `http://` to `127.0.0.1` or `localhost`; another value
  is named and ignored.

### Fixed

- `fo.py <command> -h` and `fo.py <command> --help` print the usage of that command and exit 0.
  The command does no work: no config write, no network request, no vendor CLI, no telemetry
  event. Before, `refresh --help` did a refresh, `install --help` started the installer and
  `setup --help` showed the setup questions. A `-h` or `--help` after `--` is data.
- A ledger path must be a full path (it starts with `/` or `~`). The installer refuses a relative
  answer before it creates anything; `ledger.path`, `ledger.log`, `FO_LEDGER`, `FO_LEDGER_LOG`
  and `FO_VAULT` with a relative path are a config error, and `fo.py config set` does not write
  one. Before, the answer `2` made a folder `2/` in the current folder.
- The test suite no longer depends on what listens on this machine. With a real OpenJev on
  127.0.0.1:8080 the installer skipped a question, so the scripted answers shifted. Each test now
  points the installer's OpenJev check at a closed port and runs in its own temporary folder;
  the npm tests run their CLI from the sandbox home.
- Docs: the compact OpenJev build's memory, measured with each MLX buffer cap, and its current
  request times (the earlier 1.0 s sanity figure was from the first build comparison).

### Packaging (2026-11-15)

- Telemetry is live: the project's own collector (`collector/`, Vercel Functions and Neon
  Postgres in fra1) re-applies the allowlist and stores only per-day aggregate counters: no event
  rows, no ids, no IP, no headers. The client has no install id: each event carries a fresh
  random UUID, so events cannot be linked (usage is counted, not users). One SQL statement admits against an hourly budget and writes the counters, or writes
  nothing. A per-IP firewall limit also applies. Counters older than 365 days are deleted daily.
  Still opt-in. Consent is recorded per telemetry schema version (now 4); a field change needs a
  new opt-in.
- One repository serves as the plugin and the marketplace for Claude Code, OpenAI Codex and
  Antigravity, and installs through skills.sh for other agents.
- `fo.py`: one stdlib command line for setup, doctor, providers, refresh, route, the ledger and
  telemetry.
- Jev backends: TypeSafe Jev, OpenJev (self-hosted), OpenJev on Codiv, any compatible server,
  or off (a local rule-based router).
- Interactive installer (`fo.py install`, Clack-style terminal UI, stdlib only): decision engine
  (TypeSafe key from Keychain or environment, OpenJev install and start, Codiv, none), providers
  (Claude, Codex, Antigravity; one or more, at least one signed in), telemetry consent, ledger.
- Providers through their own CLIs only: `fo.py ask` runs one read-only ask (argv, no shell,
  hard timeout, stale answers removed). No bridge, MCP server or other daemon.
- Installer review round 1 (Sol and Astra, through `fo.py ask`): a new engine choice starts a
  fresh `jev` section, so a key is never checked against the previous engine's server; the
  chosen key source (`jev.key_source`: env, keychain or file) is obeyed; each ask gets its own
  private answer file (0600 in a 0700 folder); a timeout or Ctrl-C always stops the CLI's whole
  process group; an interrupted OpenJev install can be finished; the launcher quotes its path;
  old `bridge` / `codex-plugin` settings fall back to `auto`; a gemini CLI OAuth sign-in counts;
  a lone Escape cancels; `fo.py providers` shows sign-in state.
- Installer review rounds 2-5: one rule for engine settings (kept only when the stored and the
  effective engine both match the choice; an engine picked by `FO_JEV_BACKEND` never inherits
  another engine's URL or key settings); signals held while the CLI starts, default handlers in
  the child; empty placeholders removed on every interruption; atomic private key files; the
  ledger folder checked before the config is saved; gemini OAuth files validated.
- Opt-in anonymous telemetry with an allowlist, `DO_NOT_TRACK`, CI detection, debug mode and a
  local audit log.
- The learning ledger works in any folder; `FO_VAULT` keeps an Obsidian vault layout working.
- `references/rules.md`: 61 confirmed rules distilled from the maintainer's ledger.
- Hardening from a blind cross-vendor review: the Jev client redacts the key from errors and
  refuses redirects; the telemetry sender checks the exact loopback host and refuses redirects;
  the audit log is locked; `needs_independence` accepts booleans and fails closed on anything
  else; a forced but missing transport is not reachable; refresh keeps agy's Keychain guard unless
  `refresh.agy_keychain_fallback` is on; the privacy notice ships inside the skill.
- Round 2: the audit log lock waits at most 0.5 s and an unaudited event is never sent; the key
  is redacted before an error is shortened (also a key cut at the read limit);
  `needs_independence` accepts only yes/no/true/false/y/n with an optional note; ledger set-up
  runs under the folder lock; `config set providers.<vendor>.model` works (the `command` key was later removed).
- Round 3: Jev errors never show the server's response body (status code and a local hint only);
  a judge number that is not a finite probability in [0, 1] stops the route; a ledger log shared
  by several ledgers is locked on the log itself; the telemetry sender has a wall-clock deadline.
- Round 4: judge values, rejected picks and protocol errors no longer echo server text; Jev requests use HTTPS, or HTTP only to loopback unless
  `jev.allow_insecure_http`; the ledger log lock follows symlinks to the real file.
- Round 5 (both reviewers approved; these close pre-existing items): `jev ping` prints the
  configured model, never the server's; a judge (Jev) never counts as an independent reviewer;
  Jev replies have an 8 MB cap.
- Round 6 (both reviewers approved 4dc7c7d; these close pre-existing items): the Jev request runs
  in a worker thread with a hard wall-clock limit covering connect, headers, chunk framing and
  body; a huge integer probability is a clean route error; ledger free text that starts with '#'
  is escaped, so it cannot forge a section heading.
- Round 7 (both reviewers approved 1d82815): `jev.timeout_s` must be a number of seconds
  (0, 3600]; `doctor` probes the ledger with a fresh temporary file, never a fixed name.
- `fo.py eval`: an eval harness for the decision engine. A sanity suite (24 System One
  questions, malformed answers are errors) and a routing suite (20 labeled tasks: pick and
  stakes accuracy, Brier score, no REJECT, independence kept), with `--repeat` stability,
  latency p50/p95 and exit codes 0/1/2. `--backend` never carries the stored engine's
  settings to another engine. No telemetry. Heuristic baseline: pick accuracy 0.60, stakes accuracy 0.778, Brier 0.132.
- OpenJev on this machine, tested end to end on a clean Mac (system Python 3.9): the installer
  finds a Python 3.10+ in the usual places (or offers `uv python install 3.12`), checks out the
  OpenJev commit it was tested with (b4339c64, 0.7.2), and lets you pick a DiffusionGemma MLX
  build pinned to an exact Hugging Face revision: Compact (mxfp4, about 14 GB, the default) or
  Standard (4-bit, about 16 GB), or any full DiffusionGemma MLX build. A running server is
  configured with the model it serves.
- Telemetry: test runs can no longer reach the live collector (a loopback sink in the test
  helpers); the 131 counters our own tests had written were removed. The collector serves a
  maintainer dashboard (`https://fo-telemetry.vercel.app/`, stats token kept in the tab's
  session storage only, strict CSP) and no longer serves its source files.
- `tests/e2e/`: an installer driver that answers prompts by their text, and scripts that make
  and compare OpenJev MLX builds with `fo.py eval`.
- `providers.<vendor>.command` was removed. It replaced the read-only command line, and two
  review rounds kept finding ways a custom command could stay writable. `fo.py ask` always runs
  its built-in read-only command; an old config with the key loads with it ignored, and
  `fo.py doctor` says to delete it. A CLI that is not on `PATH` goes in `FO_PATH_EXTRA`.
- The OpenJev launcher caps MLX's buffer pool at 1 GB for the pinned builds (peak memory 19 GB
  instead of 22, same eval results).

[Unreleased]: https://github.com/bebecap/frontier-orchestration/compare/v0.2.2...HEAD
[0.2.2]: https://github.com/bebecap/frontier-orchestration/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/bebecap/frontier-orchestration/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/bebecap/frontier-orchestration/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/bebecap/frontier-orchestration/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/bebecap/frontier-orchestration/releases/tag/v0.1.0
