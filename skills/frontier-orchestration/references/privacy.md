# Privacy and telemetry

## Summary

- Telemetry is **opt-in**. Nothing is sent until you say yes in `fo.py setup` or run
  `fo.py telemetry on`.
- When on, only these commands send an event, at most one per run, with only the fields listed
  below: `install` and `setup` (both as `fo_setup`, after the config is saved), `doctor`,
  `providers`, `refresh`, `route`, `plan`, `review`, `jev ping`, `lessons` and `ask`. `eval`,
  `config`, `telemetry`, `version`, `policy`, `triage`, every `--help`, a command that stops on bad input before it
  starts its work, and a run with an answer path (`--out`, `--out-dir`) that cannot be used send
  nothing.
- Every property of an event holds a value from a closed list: a name from a fixed list, a range
  (bucket) or true or false. No free text, no path and no id that stays with one install. A count
  of 0, 1 or 2 may be sent as it is; a larger count only as a range. The only other values are a
  new random id per event, the UTC day, and the public project key, which is the same for every
  user.
- `DO_NOT_TRACK=1` always wins.

## When telemetry is off

Telemetry is off when **any** of these is true:

| Condition | How |
|---|---|
| you have not opted in | default |
| you opted out | `fo.py telemetry off`, or answered no in setup |
| `DO_NOT_TRACK=1` | the [Do Not Track](https://donottrack.sh/) convention |
| `FO_TELEMETRY=0` or `FO_TELEMETRY_DISABLED=1` | per-tool switch (an environment variable can only turn telemetry off, never on) |
| a CI environment | `CI`, `GITHUB_ACTIONS`, `GITLAB_CI`, `BUILDKITE`, `CIRCLECI`, `TRAVIS`, `TF_BUILD`, `JENKINS_URL`, `TEAMCITY_VERSION`, `BITBUCKET_BUILD_NUMBER`, `CODEBUILD_BUILD_ID` |
| this build has no collector | `data/telemetry.json` has no project key |

`FO_TELEMETRY_DEBUG=1` prints the exact event to stderr and sends nothing.

`fo.py review` starts one `fo.py ask` child per reviewer with `FO_TELEMETRY_DISABLED=1`. So the
children send nothing, and one review is one `fo_review` event. This setting also reaches the
vendor CLIs and any `fo.py` that they start inside a reviewer session, so such a nested run sends
nothing too.

## What sends an event

### Which commands send an event

| Command | Event | Sent when |
|---|---|---|
| `fo.py setup`, `fo.py install` | `fo_setup` | after the config is saved, and only when the setup values other than `host` and `fo_version` differ from the last setup that the collector accepted (see "Setup is sent only when it changed") |
| `fo.py doctor` | `fo_doctor` | after the checks; `ok` is false when a check found a problem |
| `fo.py providers` | `fo_providers` | after the providers are shown; `ok` is always true |
| `fo.py refresh` | `fo_refresh` | after the refresh; `ok` is false when it failed. The background worker (`--worker`) sends nothing |
| `fo.py route` | `fo_route` | after the task file was read, when the route ends or fails. `route --check` sends nothing |
| `fo.py plan` | `fo_plan` | after the task file was read, when the graph check ends: one event for a plan that passes and for a plan that the check refuses |
| `fo.py review` | `fo_review` | after every reviewer ended. Nothing when the review is refused, when you stop it (Ctrl-C or SIGTERM), or when a reviewer could not use its answer file |
| `fo.py jev ping` | `fo_jev_ping` | after the ping ends or fails |
| `fo.py lessons` | `fo_lessons` | after the command line was read, when the subcommand ends or fails. Nothing for bad input (see below) |
| `fo.py ask` | `fo_ask` | after the vendor CLI ended, or when the provider layer refused the ask for a config or host reason (`ask_status` = `refused`). Nothing when the `--out` path cannot be used |

### Bad input sends nothing

A command that stops with an error before it starts its work sends nothing. These are the cases:

1. A command line that the command refuses: an unknown subcommand, a missing file name or a
   missing required flag, a flag without its value, or a flag or flag value that the command
   refuses (it stops with an error before its work).
2. A file named on the command line that cannot be read, is not UTF-8, is not JSON, or has the
   wrong top-level shape.
3. A ledger reference that you typed and that does not resolve: an unknown lesson id, a bad run
   id, a run note that does not exist or that cannot be found (its folder cannot be listed), for
   `lessons run-round` and `review --run` a run note whose fix rounds the round cap cannot count
   (it cannot be read, its frontmatter is broken, or a round row is malformed), a run note that
   already exists, a duplicate rule without `--force`, or a retired lesson without `--unretire`.
4. An answer path that cannot be used, found before a vendor CLI starts. For `ask`: an `--out`
   that is a folder, a symbolic link, a file with other hard links, a file that you cannot write,
   a file that another run is using, or a file in a folder that you cannot write or that cannot be
   made. For `review`: an `--out-dir` that is not a folder, that you cannot write, or that cannot
   be made. `ask` then exits with code 3. If one reviewer of a `review` stops in this way, the
   whole review sends nothing.

Of the commands that send an event, only `lessons` and `review` refuse a flag or a word that they
do not know. The other commands that send an event ignore a flag that they do not know and extra
words after the words that they use. Such a run does its work and sends its event, the same as
the run without the ignored words. `review`, `route`, `setup` and `lessons run-round` refuse a
flag with a value that you give two times: the run stops before its work and sends nothing. The
other `lessons` commands use the last copy of a flag that you give two times, and the other
commands use the first copy. The text of a flag or a word is never sent.

A result of the work is counted with a closed kind. Examples: the graph check of a readable plan
(`plan_refusal`), a route rule or a Jev reply (`error_kind`), an ask that the provider layer
refuses for a config or host reason (`ask_status=refused`), a vendor CLI that cannot start or that
ends with an error (`ask_status=failed`), a reviewer with no verdict, doctor problems, lint
problems, and a ledger that cannot be written (`ok=false`).

## What one event contains

The schema is an allowlist in `skills/frontier-orchestration/scripts/fo_telemetry.py`. Each event
has its own list of fields. Any other key, any key that is not on the list of that event, and any
value outside its list, is dropped before sending. A test fails if this changes.

### Fields on every event

| Field | Values |
|---|---|
| `fo_version` | the skill version, only when it is a release that this build lists (`0.1.0`, `0.1.1`); any other version (a fork or a later build) is sent as `other` |
| `host` | the agent host that runs the command: `claude-code`, `codex`, `agy`, `unknown`, `other` |
| `ok` | true or false |
| `distinct_id` | a new random UUID for every event, never reused (the PostHog format needs the field). It is sent with the event and kept in your local audit log; this project's collector ignores it and stores nothing derived from it |
| `timestamp` | the start of the UTC day, for example `2026-11-20T00:00:00+00:00`. The collector ignores it |
| fixed fields | always the same values: `schema` (the schema version, now 5), `$lib` = `frontier-orchestration`, `$geoip_disable` = true, `$process_person_profile` = false |

### Fields per event

`fo_doctor`, `fo_providers` and `fo_refresh` have only the fields on every event.

**`fo_setup`** (`ok` is always true: it is sent only after the config is saved). These four fields
are on `fo_setup` and on no other event.

| Field | Values |
|---|---|
| `platform` | the operating system and the processor: `darwin-arm64`, `darwin-x86_64`, `linux-arm64`, `linux-x86_64`, `other` |
| `python` | the Python version in three ranges: `lt3.11` (below 3.11), `3.11-3.12`, `3.13plus` (3.13 or later) |
| `jev_backend` | the decision engine you chose: `typesafe`, `openjev`, `codiv`, `custom`, `off` |
| `vendors` | the providers that are on: `none`, `claude`, `codex`, `gemini`, `claude+codex`, `claude+gemini`, `codex+gemini`, `claude+codex+gemini` |

**`fo_jev_ping`**

| Field | Values |
|---|---|
| `error_kind` | `none` when the ping worked; else `config`, `input`, `independence`, `jev_auth`, `jev_network`, `jev_other`, `ledger`, `other` |

**`fo_route`** (the fields after `n_tasks` are sent only when the route worked)

| Field | Values |
|---|---|
| `error_kind` | `none` when the route worked; else `config`, `input`, `independence`, `jev_auth`, `jev_network`, `jev_other`, `ledger`, `other` |
| `duration` | `lt1s` (below 1 second), `1to10s`, `10to60s`, `1to5m`, `5to15m`, `gt15m` (more than 15 minutes) |
| `n_tasks` | the number of tasks in a range: `demo` (`route --demo`), `0`, `1`, `2-4`, `5-9`, `10plus` |
| `n_escalate` | whether a decision is ESCALATE: `0`, `1plus` |
| `n_reject` | whether a decision is REJECT: `0`, `1plus` |
| `n_review_tests`, `n_review_one`, `n_review_two` | whether a decision has the review tier `tests`, `one` or `two`: `0`, `1plus` each |

**`fo_plan`** (`n_waves` and `n_widest` are sent only when the plan passes)

| Field | Values |
|---|---|
| `plan_refusal` | `none` when the plan passes; else the kind of problem: `field`, `cycle`, `write_overlap`, `verify_missing`, `review_no_deps`, `integrate_missing`, `several` (two or more kinds), `other` |
| `n_tasks` | the number of tasks: `0`, `1`, `2-4`, `5-9`, `10plus` |
| `n_waves` | the number of waves: `0`, `1`, `2-4`, `5-9`, `10plus` |
| `n_widest` | the number of tasks in the widest wave: `0`, `1`, `2-4`, `5-9`, `10plus` |

**`fo_review`** (`ok` is true when every reviewer has status `ok`)

| Field | Values |
|---|---|
| `duration` | the wall-clock time: `lt1s`, `1to10s`, `10to60s`, `1to5m`, `5to15m`, `gt15m` |
| `n_reviewers` | `1`, `2`, `3-4` |
| `n_no_verdict` | the reviewers with a status other than `ok`: `0`, `1`, `2plus` |
| `review_claude`, `review_codex`, `review_gemini` | per vendor: `unused` (no reviewer of that vendor), `ok`, `timeout`, `failed` (also an empty answer, and a reviewer that the provider layer refused, for example no transport or the vendor is off in the config). With two reviewers of one vendor, the worse status is sent |

A review in which a reviewer could not use its answer file sends nothing, so `failed` never stands
for an answer path that cannot be used.

**`fo_lessons`** (on a failure, only `subcommand` and `ok` = false are sent)

| Field | Values |
|---|---|
| `subcommand` | `recall`, `add`, `reinforce`, `contradict`, `retire`, `run-new`, `run-time`, `run-close`, `lint`, `init` |
| `stage` | `run-time` only: `write`, `check`, `review`, `verify`, `fix`, `integrate`, `wait`, `other` |
| `slowest_stage` | `run-close` only: one of the eight stages, or `none` |
| `recorded_time` | `run-close` only, the sum of the recorded stage times: `none` (no valid row), `lt10m`, `10to60m`, `1to4h`, `gt4h` |
| `n_recalled` | `recall` only, the number of lessons shown: `0`, `1`, `2-5`, `6plus` |

`run-round` and `rounds` are not in the schema 5 `subcommand` list. Their `fo_lessons` event has
`ok` and no `subcommand`. No round number, reviewer, verdict, cause, count, date, fix design
or note is sent.

**`fo_ask`**

| Field | Values |
|---|---|
| `ask_vendor` | `claude`, `codex`, `gemini` |
| `ask_status` | `ok`; `failed` (the vendor CLI ran and failed, or could not start); `timeout`; `empty` (the CLI ended with no answer); `refused` (the provider layer refused the ask for a config or host reason, and no CLI ran). An answer path that cannot be used sends no event, so it is never `failed` and never `refused` |
| `ask_tier` | the tier of the `--model` you gave: `default` (no `--model`), `top`, `frontier`, `mid`, `small`, or `other` (a model that the shipped roster does not list for that vendor, or one with another tier). The model text itself is never sent |
| `duration` | `lt1s`, `1to10s`, `10to60s`, `1to5m`, `5to15m`, `gt15m`; not sent with `refused` |

Some vendor and tier pairs name exactly one public model in the shipped roster: `claude` with
`top`, `frontier`, `mid` or `small`, and `gemini` with `small`. For those pairs, `ask_tier` shows
which model you asked for.

### How few combinations an event can have

On every event, only two fields describe your install and not the run: `host` (5 values) and
`fo_version` (at most 4 stored values: the listed versions and `other`). Together they have at most
20 values. The fields that describe your machine and your config are on `fo_setup` only. Each
event, `host` and `fo_version` included, has at most 20,000 possible combinations of all
its fields. A test counts them through the real code. There is no install id, session id or run id,
so two events cannot be linked.

## What is never sent

Prompts, task text, task ids, model ids you route or ask for, model output, file paths,
repository names or remotes, user names, hostnames, IP-derived location, environment variables,
error messages, stack traces, the text of a flag or a word you typed, API keys, exact counts above
2, any persistent identifier, or any hash of these.

## Where it goes

Events go by HTTPS to the project's own collector, `https://fo-telemetry.vercel.app/api/e`. Its
full source is in `collector/` of this repository. It runs as Vercel Functions in `fra1`
(Frankfurt) with a Neon Postgres database in the same region.

- The collector applies the same allowlist again. The schema 5 list is
  `collector/schema-v5.json`; a test keeps it equal to the client's. `collector/schema.json` is
  the frozen schema 4 list. Each schema file has a pinned digest, so a changed list must be a new
  schema number. `GET https://fo-telemetry.vercel.app/api/e` prints the schemas that the collector
  accepts, the digest of each, and its version list.
- The collector keeps `fo_version` only when it is in `collector/versions.json` (at most 3
  versions); it stores any other version as `other`. This applies to schema 4 events too.
- Older clients send schema 4. The collector accepts schema 4 until 2027-05-31 (UTC), and answers
  400 after that day. It answers 400 to a schema that it does not know, and stores nothing.
- **No event and no id is stored.** One database transaction admits the event and adds 1 to
  counters: one for the event name, per UTC day, and one for each kept property value, per UTC ISO
  week (a week starts on Monday). A value is stored under `<event>.<key>`, for example
  `route.n_tasks`; `host` and `fo_version` are stored under `any.host` and `any.fo_version`.
  Schema 4 events add per-day counters with the plain field names, as before. There is no install
  id, so the project counts usage, not users (the Homebrew approach).
- If a week holds only one event of a kind, the counters of that week show what that event held.
- Each field keeps at most 100 distinct values per period, plus one `(overflow)` row; a new value
  after that is counted under `(overflow)` instead of its own name. This holds for concurrent
  events too: the collector counts the values under a lock for that period and field.
- Kept: the counters and a global count of admitted events per hour (about two days, for the
  write budget). A day counter is kept 365 days. A week counter is kept until the last day of its
  week is 365 days old, so up to 371 days after the Monday that starts the week.
- Week periods protect the stored counters and the stats API. They do not protect the history
  of the database: PostgreSQL internals (row metadata) can show which counters one event changed
  until those rows are next updated, and Neon keeps a history of the database for point-in-time
  restore. The project does not read them.
- It never stores the IP address or any header. The event endpoint reads only the `Content-Type`
  header, to refuse anything that is not `application/json`, and the `Content-Length` header, to
  refuse a body over 8192 bytes before it is read. The collector and the Vercel platform still see
  when each request arrives and the IP it comes from. Vercel's platform keeps its own short request
  logs, which include the IP, under Vercel's retention policy, and a Vercel Firewall rule limits
  each IP to 60 events per hour; this project reads neither.
- The hourly budget (2000 admitted events) stops counting: over the limit, or when the transaction
  fails, no counter changes and the event is dropped. (PostgreSQL may still touch the budget row
  internally, for example to lock it.) If the connection fails after the database committed, the
  collector cannot know and answers 503 although the counters changed. The command that sent the
  event is never affected.
- A daily job deletes day counters that are 365 days old or older, week counters whose last day is
  365 days old or older, and budget rows older than two days. `/api/stats` shows at most the last
  365 days, and its weekly counts start on the Monday of the first of those days, so it never asks
  for a week that was deleted.
- The maintainer sees only the aggregate counts and the global per-hour budget use
  (`/api/stats`, token protected).
- The counters are not authenticated: the client's project key is public, so anyone can send
  events that pass the allowlist and inflate the counts, within the per-IP and hourly limits.
  Read every number as an approximate upper bound, not an exact count of real use.

The event format is PostHog-compatible, so a fork can point `FO_TELEMETRY_ENDPOINT` and
`FO_TELEMETRY_KEY` at its own collector or a PostHog project.

The sender runs as a detached process with a 3 second limit and no retry; a failure never changes
a command's result. Every event is first written to a local audit log,
`~/.local/state/frontier-orchestration/telemetry-log.jsonl` (mode 0600, last 500 events).
`fo.py telemetry log` prints it. There is no install id; files an earlier build kept
(`telemetry-id.json` and flag files) are deleted on the next run.

### Deploy order

A new schema reaches the collector first. The project deploys a collector that accepts the new
schema, checks the digest that it prints against the schema file, and only then releases a client
that sends it (see `CONTRIBUTING.md`). If a client sent a schema that the live collector does not
accept, the collector would answer 400 and count nothing. A setup is then sent again (see below);
any other event of that time is lost.

### Setup is sent only when it changed

`fo_setup` is sent only when its values other than `host` and `fo_version` differ from the last
setup that the collector accepted. A new skill version or a new agent host alone sends no
`fo_setup`.
After a send, the sender writes `telemetry-setup.json` in the state folder (mode 0600), and only
when the collector answers with success. If the send fails (no network, the 3 second limit, or the
collector refuses it), the next `setup` or `install` sends the same values again. If the collector
counts the event but its answer is an error or is lost, the same values can be counted two times.

- The file holds only the `fo_setup` values other than `host` and `fo_version` that the
  collector accepted (they are also in the audit log) and the schema number. It holds no path,
  and it is never sent.
- The state path and values go to the sender through a pipe, never on its command line.
- Two setup events from one person can still carry the same values, for example A, then B, then
  A again.
- `FO_TELEMETRY_DEBUG=1` never reads or writes this file. `fo.py telemetry off` leaves it in place.

## Other data flows

- **Jev**: `fo.py route` sends the task attributes and model descriptions in your spec to the Jev
  backend you chose. With `openjev` on your own machine, nothing leaves it.
- **Vendors**: reviews and delegations go to the vendors you enabled, under their own terms.
- **Ledger**: lessons and runs stay in a local folder you choose.

Your consent is recorded with the schema version (now 5). When a release changes the event fields,
the version goes up and telemetry stays off until you opt in again (`fo.py telemetry on`).
