// node --test --experimental-test-module-mocks
// GET /api/stats with a stubbed db(): no network, no database, no npm install needed.
import { test, mock, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";

assert.equal(typeof mock.module, "function",
  "run with: node --test --experimental-test-module-mocks (node >= 22.3)");

// The stub stands in for _db.js, so the Neon driver is never loaded.
let calls = [], answer = () => [], fail = false;
function fakeSql(strings, ...values) {
  const text = strings.join("$");
  calls.push({ text, values });
  if (fail) return Promise.reject(new Error("database down"));
  return Promise.resolve(answer(text));
}
mock.module(new URL("../api/_db.js", import.meta.url).href, { namedExports: { db: () => fakeSql } });
process.env.FO_BUDGET_PER_HOUR = "100";  // read once, when the module loads (as in e.js)
const { GET } = await import("../api/stats.js");
const { budgetPerHour } = await import("../api/_budget.js");
const { RETENTION_DAYS, WEEK_RETENTION_DAYS } = await import("../api/prune.js");

const TOKEN = "test-stats-token";
const req = (query = "", auth = `Bearer ${TOKEN}`) =>
  new Request(`https://collector.test/api/stats${query}`, { headers: auth ? { authorization: auth } : {} });

const ROWS = [
  { field: "event", value: "route", n: 7 },
  { field: "event", value: "ask", n: 3 },
  { field: "os", value: "darwin", n: 8 },
  { field: "os", value: "linux", n: 2 },
  { field: "tasks", value: "10", n: 1 },
  { field: "tasks", value: "2", n: 1 },
];
const DAILY = [
  { day: "2026-11-13", value: "ask", n: 1 },
  { day: "2026-11-13", value: "route", n: 4 },
  { day: "2026-11-15", value: "ask", n: 2 },
  { day: "2026-11-15", value: "route", n: 3 },
];
const BUDGET = [
  { hour: "2026-11-15T10", n: 40 },
  { hour: "2026-11-15T11", n: 100 },
  { hour: "2026-11-15T12", n: 99 },
];
// The ?field= query names its date column "period"; the series query names it "day".
const isFieldQuery = (text) => text.includes("AS period");
const isSeriesQuery = (text) => text.includes("to_char(day") && !isFieldQuery(text);
const isBudgetQuery = (text) => text.includes("fo_budget");

// The response before this change, computed the old way, so the old fields are proven unchanged.
function oldBody(days, rows) {
  const counts = Object.create(null);
  for (const r of rows) { (counts[r.field] ??= Object.create(null))[r.value] = r.n; }
  return { days, events: Object.values(counts.event || {}).reduce((a, b) => a + b, 0), counts };
}

// A fixed clock: Sunday 2026-11-22 (UTC). weeks_from depends on it.
const NOW = Date.parse("2026-11-22T12:00:00Z");
afterEach(() => { mock.timers.reset(); });

beforeEach(() => {
  mock.timers.enable({ apis: ["Date"], now: NOW });
  process.env.STATS_TOKEN = TOKEN;
  calls = [];
  fail = false;
  answer = (text) => (isBudgetQuery(text) ? BUDGET : isSeriesQuery(text) ? DAILY : ROWS);
});

test("401 with no-store and no database call without the right token", async () => {
  for (const auth of [null, "Bearer wrong", `bearer ${TOKEN}`, TOKEN, `Bearer ${TOKEN}x`]) {
    const res = await GET(req("", auth));
    assert.equal(res.status, 401, String(auth));
    assert.equal(res.headers.get("cache-control"), "no-store");
    assert.equal(await res.text(), "");
  }
  delete process.env.STATS_TOKEN;  // an unset token must never mean "open"
  const res = await GET(req("", "Bearer "));
  assert.equal(res.status, 401);
  assert.equal(res.headers.get("cache-control"), "no-store");
  assert.equal(calls.length, 0);
});

test("old fields unchanged, plus series and fields", async () => {
  const res = await GET(req("?days=7"));
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("cache-control"), "no-store");
  assert.match(res.headers.get("content-type"), /application\/json/);
  const body = await res.json();
  const { series, fields, budget, by_event, weeks_from, ...old } = body;
  assert.deepEqual(old, JSON.parse(JSON.stringify(oldBody(7, ROWS))));
  assert.deepEqual(Object.keys(body), ["days", "events", "counts", "series", "fields", "budget", "by_event", "weeks_from"]);
  assert.deepEqual(by_event, {});
  assert.equal(weeks_from, "2026-11-16");
  assert.equal(body.events, 10);
  assert.deepEqual(series, [
    { day: "2026-11-13", counts: { ask: 1, route: 4 } },
    { day: "2026-11-15", counts: { ask: 2, route: 3 } },
  ]);
  assert.deepEqual(fields, ["event", "os", "tasks"]);
  // The original aggregate query is still the one that makes "counts".
  const agg = calls.find((c) => !isSeriesQuery(c.text) && !isBudgetQuery(c.text));
  assert.match(agg.text, /SELECT field, value, sum\(n\)::int AS n FROM fo_counts/);
  assert.match(agg.text, /GROUP BY field, value ORDER BY field, n DESC/);
  const per = calls.find((c) => isSeriesQuery(c.text));
  assert.match(per.text, /field = 'event'/);
  assert.match(per.text, /ORDER BY day/);
});

test("series keeps the database's day order and folds rows of one day together", async () => {
  answer = (text) => (isSeriesQuery(text)
    ? [{ day: "2026-11-01", value: "setup", n: 2 }, { day: "2026-11-02", value: "ask", n: 1 },
       { day: "2026-11-02", value: "route", n: 5 }]
    : [{ field: "event", value: "route", n: 5 }, { field: "event", value: "setup", n: 2 },
       { field: "event", value: "ask", n: 1 }]);
  const body = await (await GET(req())).json();
  assert.deepEqual(body.series.map((p) => p.day), ["2026-11-01", "2026-11-02"]);
  assert.deepEqual(body.series[1].counts, { ask: 1, route: 5 });
  assert.deepEqual(body.fields, ["event"]);
});

test("empty window: zero events, empty series and fields", async () => {
  answer = () => [];
  const body = await (await GET(req("?days=90"))).json();
  assert.deepEqual(body, { days: 90, events: 0, counts: {}, series: [], fields: [], budget: { per_hour: 100, hours: [] },
    by_event: {}, weeks_from: "2026-08-24" });
});

test("days is clamped to 1..365 and reaches both queries", async () => {
  const cases = [["", 30], ["?days=7", 7], ["?days=90", 90], ["?days=1", 1], ["?days=-5", 1],
    ["?days=0", 30], ["?days=366", 365], ["?days=99999", 365], ["?days=abc", 30], ["?days=12.9", 12]];
  for (const [q, want] of cases) {
    calls = [];
    const body = await (await GET(req(q))).json();
    assert.equal(body.days, want, q);
    const counted = calls.filter((c) => !isBudgetQuery(c.text));
    assert.equal(counted.length, 2, q);
    for (const c of counted) assert.equal(c.values[0], want, q);
    // The counts query also gets the first week of the window, for the dotted (weekly) rows.
    const agg = counted.find((c) => !isSeriesQuery(c.text));
    assert.deepEqual(agg.values, [want, body.weeks_from], q);
    assert.deepEqual(counted.find((c) => isSeriesQuery(c.text)).values, [want], q);
  }
});

test("a database error is a 503 with no-store, not a cached 500 page", async () => {
  fail = true;
  const res = await GET(req());
  assert.equal(res.status, 503);
  assert.equal(res.headers.get("cache-control"), "no-store");
});

test("budget: use per UTC hour for the last 48 hours, oldest first, saturated at the limit", async () => {
  const body = await (await GET(req("?days=7"))).json();
  assert.deepEqual(body.budget, {
    per_hour: 100,
    hours: [
      { hour: "2026-11-15T10", n: 40, saturated: false },
      { hour: "2026-11-15T11", n: 100, saturated: true },
      { hour: "2026-11-15T12", n: 99, saturated: false },
    ],
  });
  const q = calls.filter((c) => isBudgetQuery(c.text));
  assert.equal(q.length, 1);
  assert.match(q[0].text, /SELECT hour, n FROM fo_budget/);
  assert.match(q[0].text, /interval '47 hours'/);  // this hour and the 47 before it
  assert.match(q[0].text, /ORDER BY hour/);
  assert.deepEqual(q[0].values, [], "the window does not depend on days");
});

test("a budget query error is a 503 too", async () => {
  answer = (text) => (isBudgetQuery(text) ? Promise.reject(new Error("budget down")) : []);
  const res = await GET(req());
  assert.equal(res.status, 503);
  assert.equal(res.headers.get("cache-control"), "no-store");
});

test("budgetPerHour: a positive integer, else the default 2000 (the rule e.js uses)", () => {
  const cases = [[null, 2000], ["", 2000], ["abc", 2000], ["0", 2000], ["-5", 2000], ["1.5", 2000],
    ["1", 1], ["500", 500], ["2000", 2000]];
  for (const [raw, want] of cases) assert.equal(budgetPerHour(raw), want, String(raw));
});

// ---------- schema 5: dotted (weekly) rows ----------

const V5_ROWS = [
  { field: "event", value: "route", n: 4 },
  { field: "event", value: "review", n: 2 },
  { field: "os", value: "darwin", n: 1 },
  { field: "any.host", value: "codex", n: 5 },
  { field: "any.fo_version", value: "0.1.1", n: 5 },
  { field: "route.n_escalate", value: "0", n: 3 },
  { field: "route.n_escalate", value: "1plus", n: 1 },
  { field: "review.n_no_verdict", value: "0", n: 2 },
  { field: "review.x.y", value: "z", n: 1 },  // split at the first dot only
];
const v5answer = (text) => (isBudgetQuery(text) ? [] : isSeriesQuery(text) ? [] : V5_ROWS);

test("by_event shape, any group, weeks_from", async () => {
  answer = v5answer;
  const res = await GET(req("?days=7"));
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.deepEqual(body.by_event, {
    any: { host: { codex: 5 }, fo_version: { "0.1.1": 5 } },
    route: { n_escalate: { 0: 3, "1plus": 1 } },
    review: { n_no_verdict: { 0: 2 }, "x.y": { z: 1 } },
  });
  assert.equal(body.weeks_from, "2026-11-16");
  for (const [q, want] of [["?days=1", "2026-11-16"], ["?days=30", "2026-10-19"], ["?days=365", "2025-11-17"]]) {
    assert.equal((await (await GET(req(q))).json()).weeks_from, want, q);
  }
  // Bare rows use the day window; dotted rows use whole weeks from weeks_from.
  const agg = calls.find((c) => !isSeriesQuery(c.text) && !isBudgetQuery(c.text) && !isFieldQuery(c.text));
  assert.match(agg.text, /strpos\(field, '\.'\) = 0 AND day > \(now\(\) AT TIME ZONE 'utc'\)::date - \$::int/);
  assert.match(agg.text, /strpos\(field, '\.'\) > 0 AND day >= \$::date/);
});

test("dotted rows never appear in counts", async () => {
  answer = v5answer;
  const body = await (await GET(req())).json();
  assert.deepEqual(body.counts, { event: { route: 4, review: 2 }, os: { darwin: 1 } });
  assert.deepEqual(body.fields, ["event", "os"]);
  assert.equal(body.events, 6);
});

test("field accepted: event, host, review.n_no_verdict, any.host", async () => {
  const FIELD_ROWS = [{ period: "2026-11-16", value: "0", n: 3 }, { period: "2026-11-16", value: "1", n: 1 },
    { period: "2026-11-09", value: "0", n: 2 }];
  for (const field of ["event", "host", "os", "tasks", "fo_version", "python", "via_codex", "ok",
    "review.n_no_verdict", "route.n_escalate", "setup.platform", "any.host", "any.fo_version"]) {
    calls = [];
    answer = (text) => (isFieldQuery(text) ? FIELD_ROWS : []);
    const res = await GET(req(`?days=7&field=${encodeURIComponent(field)}`));
    assert.equal(res.status, 200, field);
    assert.equal(res.headers.get("cache-control"), "no-store", field);
    const body = await res.json();
    assert.ok(Array.isArray(body.field_series), field);
    const q = calls.filter((c) => isFieldQuery(c.text));
    assert.equal(q.length, 1, field);
    assert.equal(q[0].values[0], field, `${field}: the name is a parameter, never SQL text`);
    assert.doesNotMatch(q[0].text, new RegExp(field.replace(".", "\\.")), field);
  }
});

test("field 400: review.os, route.host, route.fo_version, x;drop, nosuch.ok, empty", async () => {
  for (const field of ["review.os", "route.host", "route.fo_version", "x;drop", "x';DROP TABLE fo_counts;--",
    "nosuch.ok", "", "route.", ".ok", "any.ok", "any.platform", "route.platform", "__proto__", "constructor",
    "event.route", "plan.n_waves.x", "schema", "config.ok", "toString", "EVENT", " event"]) {
    calls = [];
    const res = await GET(req(`?field=${encodeURIComponent(field)}`));
    assert.equal(res.status, 400, JSON.stringify(field));
    assert.equal(res.headers.get("cache-control"), "no-store", field);
    assert.equal(await res.text(), "", field);
    assert.equal(calls.length, 0, `${field}: no database call`);
  }
  // A field check never runs before auth: an unknown caller learns nothing about names.
  const res = await GET(req("?field=x;drop", "Bearer wrong"));
  assert.equal(res.status, 401);
});

test("field_series period is day for bare and week for dotted", async () => {
  answer = (text) => (isFieldQuery(text)
    ? [{ period: "2026-11-20", value: "route", n: 2 }, { period: "2026-11-20", value: "ask", n: 1 },
       { period: "2026-11-21", value: "route", n: 4 }]
    : []);
  calls = [];
  let body = await (await GET(req("?days=7&field=event"))).json();
  assert.equal(body.period, "day");
  assert.deepEqual(body.field_series, [
    { period: "2026-11-20", counts: { route: 2, ask: 1 } },
    { period: "2026-11-21", counts: { route: 4 } },
  ]);
  let q = calls.find((c) => isFieldQuery(c.text));
  assert.deepEqual(q.values, ["event", 7]);
  assert.match(q.text, /day > \(now\(\) AT TIME ZONE 'utc'\)::date - \$::int/);

  answer = (text) => (isFieldQuery(text) ? [{ period: "2026-11-16", value: "1plus", n: 2 }] : []);
  calls = [];
  body = await (await GET(req("?days=7&field=route.n_escalate"))).json();
  assert.equal(body.period, "week");
  assert.deepEqual(body.field_series, [{ period: "2026-11-16", counts: { "1plus": 2 } }]);
  q = calls.find((c) => isFieldQuery(c.text));
  assert.deepEqual(q.values, ["route.n_escalate", "2026-11-16"]);
  assert.match(q.text, /day >= \$::date/);
  // Without ?field= the answer has no field_series and no period.
  answer = () => [];
  body = await (await GET(req("?days=7"))).json();
  assert.equal("field_series" in body, false);
  assert.equal("period" in body, false);
});

test("no-store on 200, 400, 401, 404", async () => {
  const cases = [[req("?days=7"), 200], [req("?field=nosuch"), 400], [req("", "Bearer wrong"), 401],
    [new Request("https://collector.test/api/stats/", { headers: { authorization: `Bearer ${TOKEN}` } }), 404],
    [req("?field=any.host"), 200]];
  for (const [r, status] of cases) {
    const res = await GET(r);
    assert.equal(res.status, status, r.url);
    assert.equal(res.headers.get("cache-control"), "no-store", r.url);
  }
});

test("the longest window never reaches a week that prune deleted, on every weekday", async () => {
  const DAY = 86400000;
  assert.equal(RETENTION_DAYS, 365);
  assert.equal(WEEK_RETENTION_DAYS, RETENTION_DAYS + 6);
  for (let i = 0; i < 7; i++) {
    const now = NOW + i * DAY;
    mock.timers.setTime(now);
    const body = await (await GET(req("?days=99999"))).json();
    assert.equal(body.days, RETENTION_DAYS);
    const today = Date.parse(new Date(now).toISOString().slice(0, 10));
    const age = (today - Date.parse(body.weeks_from)) / DAY;
    // prune.js deletes a week row when its Monday is WEEK_RETENTION_DAYS or more days old.
    assert.ok(age < WEEK_RETENTION_DAYS, `${body.weeks_from} is kept`);
    assert.ok(age + 7 >= WEEK_RETENTION_DAYS, `${body.weeks_from}: the week before it is gone`);
  }
});
