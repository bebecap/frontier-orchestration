# Telemetry

> `fo.py` on this page is short for `python3 -I <skill folder>/scripts/fo.py`. See
> the top of [install.md](install.md) for the skill folder.

Telemetry is **opt-in**. Nothing is sent until you say yes in setup, or run
`fo.py telemetry on`. Your agent must not answer the setup question for you.

## What it sends

When telemetry is on, these commands send at most one anonymous event per run: `install` and
`setup` (as `fo_setup`), `doctor`, `providers`, `refresh`, `route`, `plan`, `review`, `jev ping`,
`lessons` and `ask`. A command that stops on bad input before it starts its work sends nothing.
This includes an `--out` or `--out-dir` path that cannot be used. The full rule is in
[PRIVACY.md](../PRIVACY.md#bad-input-sends-nothing).

Each event holds only fields from a fixed allowlist, and every value comes from a closed list. For
example: the command, the skill version (a listed release or `other`), the agent host, the outcome
(`ok`), a range for the time (`1to10s`), a range for the number of tasks (`2-4`), and a closed
status (`ask_status` = `timeout`). The platform, the Python version range, the engine kind and the
enabled providers go only on `fo_setup`. There is no install id, so events cannot be linked.

It never sends prompts, task text, file paths, repository names, model output, error text, host
names, user names or keys. A count of 0, 1 or 2 may be sent as it is; a larger count only as a
range. `fo.py eval` sends no telemetry.

`fo.py policy` and `fo.py triage` send nothing. The review profile, the round number, the round
cap, the fix floor and the triage counts are not sent by any command: `route`, `review`,
`lessons` and `setup` send the same fields as before. These values are candidates for schema 6
only; schema 5 does not have them.

`fo.py review` runs its reviewers with telemetry off, so one review sends one `fo_review` event and
no `fo_ask` events. A vendor CLI that a reviewer starts, and any `fo.py` run inside it, also sends
nothing.

`fo_setup` is sent only when the setup values other than `host` and `fo_version` changed since the
last setup that the collector accepted. A new version or a new agent host alone sends no
`fo_setup`. To know that, the sender writes those accepted values to `telemetry-setup.json` in the
state folder, after the collector answers with success. This file is never sent.

## Where it goes

Events go to the project's own collector. The collector keeps only daily and weekly counters:
the count of each event per day, and the count of each field value per week. It stores no event,
no id and no IP address. A day counter is deleted when it is 365 days old. A week counter is
deleted when the last day of its week is 365 days old, so it is kept up to 371 days. The collector
source is in [`collector/`](../collector/).

The maintainer reads the counters on a dashboard at <https://fo-telemetry.vercel.app/>. It needs
a stats token.

## Commands

```bash
fo.py telemetry status     # on or off, and why
fo.py telemetry on         # opt in
fo.py telemetry off        # opt out
fo.py telemetry log        # the last 20 events this machine sent
fo.py telemetry log 100    # the last 100 (the local log keeps the newest 500)
```

Telemetry is also off when `DO_NOT_TRACK=1`, `FO_TELEMETRY=0` or `FO_TELEMETRY_DISABLED=1` is
set, or in a CI environment. No environment variable can turn it on. `FO_TELEMETRY_DEBUG=1`
prints the event and sends nothing.

The full field list, the retention rules and the other data flows are in
[PRIVACY.md](../PRIVACY.md).

Next: [troubleshooting.md](troubleshooting.md).
