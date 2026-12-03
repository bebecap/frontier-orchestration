# Telemetry collector

The server side of frontier-orchestration's opt-in telemetry (see `../PRIVACY.md`). Vercel
Functions in `fra1` (Frankfurt) with a Neon Postgres database in the same region.

- `POST /api/e`: one event. The allowlist of the event's schema (see "Schemas" below; the same
  file the client uses) is applied again. No event and no id is stored: one transaction of two SQL
  statements, sent in one round trip, admits the event against the hourly budget and, only if
  admitted, adds 1 to counters for the event name and each allowlisted property value (see
  "Counters and periods" below). There is no install id. It
  reads only the `Content-Type` and
  `Content-Length` headers and stores no header and no IP. Anything but `application/json` is a
  415, so a web page cannot make a visitor's browser send an event without a CORS preflight,
  which this endpoint never allows. A `Content-Length` over 8192 is a 413 before the body is
  read; the body size is checked again after reading, because the header can be missing or
  wrong. Order of checks: path (404), content type (415), `Content-Length` (413), body size
  (413), JSON and allowlist (400), hour full (429), database.
- Exact paths only: Vercel also sends `/api/e/`, `/api/e.js`, `/api/e/x` and the like to the same
  function, and a Firewall rule that matches the exact path does not cover them. So every handler
  (`/api/e` POST and GET, `/api/stats`, `/api/prune`) answers 404 with an empty body on any path
  that is not exactly its own (the query string does not matter; case matters). This check runs
  first, before any header, auth or body check (`api/_path.js`).
- Distinct values: each (period, field) keeps at most 100 distinct values, plus one `(overflow)`
  row. A new value after that is counted under `(overflow)`, so made-up integers or strings cannot
  grow the table without limit. The limit holds for concurrent requests too: the first statement
  takes a transaction-level advisory lock for each (period, field) of the event (key
  `period:field`), in sorted order, and
  the second statement counts the values under those locks in a new READ COMMITTED snapshot. A
  real-PostgreSQL test sends 64 concurrent new values to a field that has 99 and gets exactly 100
  values plus `(overflow)`.
- Admission: a conditional atomic hourly counter in Postgres (`FO_BUDGET_PER_HOUR` when it is a
  positive integer, else 2000; `api/_budget.js`). It is `INSERT ... ON CONFLICT DO UPDATE ...
  WHERE n < limit`, which locks the hour's row and checks its latest value, so concurrent events
  cannot pass the limit: a real-PostgreSQL test sends 64 concurrent events with 10 left and gets
  exactly 10 admitted. Over budget (429) or on a statement error (503) no counter changes (fail
  closed). A connection lost after commit returns 503 although the counters changed. A Vercel
  Firewall rule (project setting, not in this code) also allows 60
  events per IP per hour on `/api/e`.
- Hour full: after the database answers "over budget" for a UTC hour, that function instance
  answers 429 for the rest of the hour with no database call. Only a budget 429 sets this, never a
  503. It is kept in memory per instance: a new instance asks the database once, and a new hour
  asks again.
- Time limit: `vercel.json` sets `maxDuration` 10 seconds for every function in `api/`.
- `GET /api/prune`: daily cron (Bearer `CRON_SECRET`). It deletes a day counter (a bare field) when
  its day is 365 days old, a week counter (a dotted field, dated at its Monday) when the last day of
  its week is 365 days old (so the Monday is 371 days old), and hourly budget rows older than 2
  days. So a week counter is kept up to 371 days, and no event in it is deleted before it is 365
  days old.
- `GET /api/e`: a one-line text banner. It names each accepted schema with the first 16 hex
  characters of its digest, the last day of schema 4 and the `fo_version` list. With
  `versions.json` as shipped it is exactly:
  `frontier-orchestration telemetry collector. POST only. Accepts schema 4 (sha256:d87f730eaeb6d488), 5 (sha256:bf74b4fd1032bead). Schema 4 until 2027-05-31. fo_version list: 0.1.0, 0.1.1, 0.2.0. See PRIVACY.md.`
- `GET /api/stats?days=30`: aggregate counts (Bearer `STATS_TOKEN`). The answer has `days`,
  `events`, `counts` (`{field: {value: n}}`, bare fields only), `series` (events per UTC day:
  `[{day: "YYYY-MM-DD", counts: {event: n}}]`, oldest first, only days with events) and `fields`
  (the field names in `counts`), and `budget`: `{per_hour, hours: [{hour: "YYYY-MM-DDTHH", n,
  saturated}]}`, the admitted events per UTC hour for this hour and the 47 before it, oldest first,
  only hours with a row. `per_hour` is the same limit `/api/e` uses; `saturated` is `n >= per_hour`.
  `budget` does not depend on `days`. `days` is 1 to 365. Every answer, also a 400, a 401 and a
  404, has `Cache-Control: no-store`.
  - `by_event`: `{event_or_any: {key: {value: n}}}`, the dotted (weekly) rows split at the first
    dot, for example `by_event.route.n_escalate["1plus"]` and `by_event.any.host.codex`.
  - `weeks_from`: the Monday (`YYYY-MM-DD`) of the UTC ISO week of the first day of the window.
    With `days` at most 365, prune has not deleted this week or a later one, so every week that the
    answer covers is still stored.
    `by_event` sums whole weeks from that Monday, which can be up to 6 days before the day window.
    So a `by_event` count can be larger than the matching `event` total in `counts`.
  - `?field=<name>` (optional): the counts of one field per period, as `field_series`
    (`[{period: "YYYY-MM-DD", counts: {value: n}}]`, oldest first) and `period` (`day` for a bare
    field, `week` for a dotted one). Accepted names are only the names that can be stored:
    `event`; a schema 4 field (for example `host`, `tasks`, `fo_version`); `<event>.<key>` for a
    schema 5 event and one of its own keys other than `fo_version` and `host` (for example
    `review.n_no_verdict`); `any.fo_version` and `any.host`. Any other name (for example
    `route.host`, `review.os` or an empty name) is a 400, after the token check and before any
    database call. The name goes to the database only as a query parameter.
- `/` (`public/`): the maintainer dashboard. It is a static page that calls `/api/stats`.

## Schemas

- Each schema version has its own allowlist file. `schema.json` is schema 4 (its historical name;
  frozen). Every later schema N is `schema-v<N>.json` (now `schema-v5.json`).
- A schema file never changes after it is merged. `tests/test_collector_schema.py` and
  `test/routes.test.js` pin the canonical sha256 of each file. A changed allowlist is a new
  schema number, a new file and a new pin, merged and deployed before any client sends it.
- The canonical digest is the sha256 of the file's JSON with no spaces, as Python and Node write it
  (`json.dumps(obj, separators=(",", ":"), ensure_ascii=False)` and `JSON.stringify(obj)` give
  the same bytes for these files). The first 16 hex characters:

  ```sh
  python3 -I -c 'import hashlib,json,sys;print(hashlib.sha256(json.dumps(json.load(open(sys.argv[1])),separators=(",",":"),ensure_ascii=False).encode()).hexdigest()[:16])' collector/schema-v5.json
  ```

- Accepted: schema 4 and schema 5. Schema 4 is accepted up to and including 2027-05-31 (UTC),
  then it is a 400 (`V4_LAST_DAY` in `api/_schema.js`). Any other schema number is a 400.
- Schema 4: a property is kept when its group rule passes (enum, integer 0 to 10000, boolean,
  `via` value, string pattern), on any schema 4 event.
- Schema 5: a property is kept only when it is in `event_props` of its event (any other key is
  dropped), and its group rule passes. Every schema 5 field is closed: an enum value, a bucket, a
  boolean or a listed release. `ints`, `via_keys`, `via` and `strings` are empty.
- `versions.json`: the `fo_version` values that are stored as they are. 1 to 3 versions, each
  `x.y.z` with 1 to 3 digits per part, no duplicates. Any other version string is stored as
  `other`, in schema 4 and schema 5 (a fork build such as `0.1.1+acme` is `other`). A schema 4
  value that fails the old pattern is dropped, as before. The 3-version limit keeps the stable part
  of an event (`host` x `fo_version`) at 20 values or fewer. This file is not pinned: a release adds
  its version here (and drops the oldest when there are 3) in a collector-only change, deployed
  before the client release.

## Counters and periods

`fo_counts` has one row per (period, field, value). The `day` column is the period start:

- Schema 4 rows: bare field names (`event`, `os`, `tasks`, ...), one row per UTC day.
- Schema 5 `event` row: bare, one row per UTC day.
- Every other schema 5 row: a dotted name, one row per UTC ISO week, on its Monday. `host` and
  `fo_version`, which are on every event, are stored as `any.host` and `any.fo_version`. Every
  other key is stored as `<event>.<key>` (for example `route.n_escalate`). So a dotted name always
  means a week row, and `route.host` is never stored.

Week periods protect the stored counters and the stats answer. They do not change what the
database provider keeps in its own history (Neon point-in-time restore), see "Deploy".

Tables: `schema.sql`. Environment: `DATABASE_URL`, `FO_PUBLIC_KEY` (the public key the client
sends; it only allows adding to counters), `CRON_SECRET`, `STATS_TOKEN`.

## Dashboard

Open https://fo-telemetry.vercel.app/ and enter the stats token. The token is in the maintainer's
macOS Keychain, item `FO_TELEMETRY_STATS_TOKEN`. To copy it to the clipboard without showing it:

```sh
security find-generic-password -s FO_TELEMETRY_STATS_TOKEN -w | tr -d '\n' | pbcopy
```

Do not print the token in a terminal, a log, a chat or a ticket.

- The page keeps the token in `sessionStorage`, for this tab session only. A browser can restore
  `sessionStorage` when it restores a closed tab, so closing the tab is not enough: use "Forget
  token" on a shared machine. A 401 ("Token rejected") also removes it. The token is never in the
  URL or in `localStorage`.
- The token must be visible ASCII (`!` to `~`, no spaces). The page does not store or send any
  other token, and shows "Token has invalid characters".
- The token field is `type="password"` with `autocomplete="one-time-code"`, so most browser password managers
  do not offer to save it. The field is disabled while a request runs.
- It shows the total events, events by type, a chart of events per day (7, 30 or 90 days), the
  write budget (last 48 h: events per UTC hour and the share of the hourly limit; an hour at the
  limit has a "saturated" label), and a table for each field with counts and share.
- "By command" (only when the answer has `by_event`): the label `weeks from <weeks_from>`, share
  tiles, and one card per event (and `any`) with a table per key. Each share uses its own field's
  sum, so routes that failed (they send no success-only field) do not lower a success-only share:
  routes with an escalation, with a reject, with a task at each review tier, demo routes, reviews
  with no verdict, plans refused (and the most common refusal kind), and the most common slowest
  lessons stage. The setup count is the daily `event` count of `setup`. An empty field shows `-`.
- It loads no code, style or font from another site. `vercel.json` sends a strict
  Content-Security-Policy and other security headers on every path, so the page runs only its own
  `dashboard.js` and `dashboard.css`. Field values are shown as text only.
- `outputDirectory` is `public`, so Vercel serves only the dashboard files as static files, not
  the rest of this folder.

## Tests

Node 22.3 or later. No network and no `npm install`: a stub replaces `api/_db.js`. The
real-PostgreSQL tests in `test/e.test.js` run the SQL on a throwaway local cluster when `initdb`,
`pg_ctl` and `psql` are on PATH; without them they are skipped, and say so.

```sh
cd collector && node --test --experimental-test-module-mocks
```

Vercel's platform keeps its own short request logs, which include the client IP, under Vercel's
retention policy. This code does not read them.

## Deploy

Production is the Vercel project `fo-telemetry`: run `vercel deploy --prod` from `collector/`.

Deploy gate for a schema change. A client that sends a new schema must not ship before the
collector that accepts it is live:

1. Merge the collector-only change (new `schema-v<N>.json` and its pin) and deploy it.
2. Run `curl -s https://fo-telemetry.vercel.app/api/e` and compare each `N (sha256:...)` in the
   banner with the digest one-liner above on the local file (schema 5: `bf74b4fd1032bead`;
   schema 4: `d87f730eaeb6d488`). Check the `fo_version list`.
3. Only then merge the client change.

Neon history retention (point-in-time restore window): the owner sets it to the shortest value
the plan allows. Value: not yet recorded here; the owner writes it in a later collector-only
change.

Deploy your own: `vercel link`, add a Postgres database (for example `vercel integration add
neon`), run `schema.sql`, add the variables, `vercel deploy --prod`, then point
`FO_TELEMETRY_ENDPOINT` and `FO_TELEMETRY_KEY` at it.
