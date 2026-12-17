// node --test --experimental-test-module-mocks
// POST /api/e with a stubbed db(). The real-PostgreSQL tests run the real SQL on a throwaway local
// PostgreSQL cluster (initdb, pg_ctl and psql on PATH); without them they are skipped, and say so.
// Each transaction runs in its own psql session, so concurrent requests are really concurrent.
import { test, mock, beforeEach, afterEach, before, after } from "node:test";
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

assert.equal(typeof mock.module, "function",
  "run with: node --test --experimental-test-module-mocks (node >= 22.3)");

// "stub" records the call and admits; "full" answers "over budget"; "fail" is a statement
// error; "pg" runs the statements on the local cluster. Like the Neon driver, a tagged query
// runs only when it is awaited, and sql.transaction([...], opts) runs its queries as one
// transaction in one round trip. `calls` has one entry per round trip.
let mode = "stub", calls = [];
const stubRows = () => [{ admitted: mode === "full" ? 0 : 1 }];
function fakeSql(strings, ...values) {
  const query = { strings, values };
  query.then = (ok, bad) => {
    calls.push({ text: strings.join("$"), values });
    const run = mode === "pg" ? runOnPg([query])
      : mode === "fail" ? Promise.reject(new Error("database down")) : Promise.resolve([stubRows()]);
    return run.then((results) => results[0]).then(ok, bad);
  };
  return query;
}
fakeSql.transaction = (queries, opts) => {
  calls.push({ text: queries.map((q) => q.strings.join("$")).join("\n;\n"),
    values: queries.flatMap((q) => q.values), queries, opts });
  if (mode === "pg") return runOnPg(queries, opts);
  if (mode === "fail") return Promise.reject(new Error("database down"));
  return Promise.resolve(queries.map((q, i) => (i === queries.length - 1 ? stubRows() : [])));
};
mock.module(new URL("../api/_db.js", import.meta.url).href, { namedExports: { db: () => fakeSql } });
const { POST, MAX_VALUES_PER_FIELD, OVERFLOW } = await import("../api/e.js");
const { BUDGET_PER_HOUR } = await import("../api/_budget.js");
const stats = await import("../api/stats.js");
const prune = await import("../api/prune.js");
const { clean, weekStart, VERSIONS, V4_LAST_DAY } = await import("../api/_schema.js");

const KEY = "test-public-key";
const event = (props = {}) => ({
  api_key: KEY, event: "fo_doctor", distinct_id: "00000000-0000-4000-8000-000000000000",
  properties: { schema: 4, os: "darwin", ...props }, timestamp: "2026-11-16T00:00:00Z",
});
const post = (body, type = "application/json") =>
  POST(new Request("https://collector.test/api/e", {
    method: "POST", headers: type === null ? {} : { "content-type": type },
    body: typeof body === "string" ? body : JSON.stringify(body),
  }));

// Every test runs on a fixed clock before the schema 4 last day (2027-05-31), so the schema 4
// fixtures stay valid whatever the real date is. A test moves the clock with at().
// Only Date is mocked: setTimeout stays real.
const CLOCK = Date.parse("2026-11-20T10:00:00Z");
const at = (iso) => mock.timers.setTime(Date.parse(iso));
beforeEach(() => {
  process.env.FO_PUBLIC_KEY = KEY; mode = "stub"; calls = [];
  mock.timers.enable({ apis: ["Date"], now: CLOCK });
});
afterEach(() => { mock.timers.reset(); });

test("a valid event with application/json is admitted (charset and case allowed)", async () => {
  for (const type of ["application/json", "application/json; charset=utf-8", "Application/JSON"]) {
    calls = [];
    const res = await post(event(), type);
    assert.equal(res.status, 204, type);
    assert.equal(calls.length, 1, type);
  }
});

test("any other content type is 415 and never reaches the database", async () => {
  // text/plain is what a cross-site page can send without a CORS preflight.
  for (const type of ["text/plain", "text/plain;charset=UTF-8", "application/x-www-form-urlencoded",
    "multipart/form-data; boundary=x", "application/jsonx", "", null]) {
    const res = await post(event(), type);
    assert.equal(res.status, 415, String(type));
  }
  assert.equal(calls.length, 0);
});

test("oversized, malformed and invalid events never reach the database", async () => {
  assert.equal((await post(JSON.stringify({ pad: "x".repeat(9000) }))).status, 413);
  assert.equal((await post("{")).status, 400);
  assert.equal((await post(event({ schema: 3 }))).status, 400);
  assert.equal((await post({ ...event(), event: "fo_unknown" })).status, 400);
  assert.equal((await post({ ...event(), api_key: "wrong" })).status, 400);
  assert.equal(calls.length, 0);
});

// A body stream that records whether anything read it. highWaterMark 0: no read before asked.
function trackedBody(text) {
  const state = { read: false };
  state.stream = new ReadableStream({
    pull(c) { state.read = true; c.enqueue(new TextEncoder().encode(text)); c.close(); },
  }, { highWaterMark: 0 });
  return state;
}
const postLength = (length, body, type = "application/json") =>
  POST(new Request("https://collector.test/api/e", {
    method: "POST", headers: { "content-type": type, "content-length": String(length) },
    body: body.stream, duplex: "half",
  }));

test("a Content-Length over 8192 is 413 and the body is never read", async () => {
  for (const length of [8193, 9000, 1e9]) {
    const body = trackedBody(JSON.stringify(event()));
    const res = await postLength(length, body);
    assert.equal(res.status, 413, String(length));
    assert.equal(body.read, false, `${length}: the body must not be read`);
  }
  assert.equal(calls.length, 0);
});

test("the 415 comes before the Content-Length 413", async () => {
  const body = trackedBody("x");
  assert.equal((await postLength(9000, body, "text/plain")).status, 415);
  assert.equal(body.read, false);
});

test("a Content-Length of 8192 or less is read, and the byte check still runs after", async () => {
  const ok = trackedBody(JSON.stringify(event()));
  assert.equal((await postLength(8192, ok)).status, 204);
  assert.equal(ok.read, true);
  // The header can lie: the real size is checked after reading.
  const lie = trackedBody(JSON.stringify({ pad: "x".repeat(9000) }));
  assert.equal((await postLength(10, lie)).status, 413);
  assert.equal(calls.length, 1);
});

test("after a budget 429 the same hour is 429 with no database call; a new hour asks again", async () => {
  at("2027-01-01T05:10:00Z");
  mode = "full";
  assert.equal((await post(event())).status, 429);
  assert.equal(calls.length, 1);
  mode = "stub";  // even when the database would now admit, this instance does not ask
  at("2027-01-01T05:59:59Z");
  assert.equal((await post(event())).status, 429);
  assert.equal((await post(event())).status, 429);
  assert.equal(calls.length, 1, "no database call while the hour is full");
  // An invalid event is still a 400, not a 429.
  assert.equal((await post(event({ schema: 3 }))).status, 400);
  at("2027-01-01T06:00:00Z");
  assert.equal((await post(event())).status, 204);
  assert.equal(calls.length, 2, "a new hour calls the database again");
});

test("a 503 does not mark the hour full", async () => {
  at("2027-02-01T05:10:00Z");
  mode = "fail";
  assert.equal((await post(event())).status, 503);
  assert.equal((await post(event())).status, 503);
  mode = "stub";
  assert.equal((await post(event())).status, 204);
  assert.equal(calls.length, 3);
});

test("the statement carries the per-field cap and the overflow value", async () => {
  await post(event({ fo_version: "1.2.3" }));
  assert.equal(calls.length, 1);
  assert.ok(calls[0].values.includes(MAX_VALUES_PER_FIELD));
  assert.ok(calls[0].values.includes(OVERFLOW));
  assert.match(calls[0].text, /count\(\*\) FROM fo_counts/);
});

test("one round trip: per-(day, field) locks first, then the counts, in one READ COMMITTED transaction", async () => {
  await post(event({ fo_version: "1.2.3" }));
  assert.equal(calls.length, 1);
  const { queries, opts } = calls[0];
  assert.deepEqual(opts, { isolationLevel: "ReadCommitted" });
  assert.equal(queries.length, 2);
  const [lock, counts] = queries.map((q) => q.strings.join("$"));
  assert.match(lock, /pg_advisory_xact_lock/);
  assert.match(lock, /ORDER BY k/);
  assert.doesNotMatch(lock, /fo_counts \(|fo_budget/);
  assert.match(counts, /INSERT INTO fo_counts/);
  // The lock covers every field the counts statement writes.
  assert.deepEqual(queries[0].values[1], ["event", "os", "fo_version"]);
  assert.deepEqual(queries[1].values.find(Array.isArray), ["event", "os", "fo_version"]);
});

// ---------- schema 5 ----------

const v5event = (name = "route", props = {}) => ({
  api_key: KEY, event: `fo_${name}`, distinct_id: "00000000-0000-4000-8000-000000000000",
  properties: { schema: 5, fo_version: "0.2.0", host: "codex", ok: true, ...props },
  timestamp: "2026-11-22T00:00:00+00:00",
});
// The rows of the last request, as the counts statement got them: its three unnest arrays.
function storedRows() {
  const [fields, values, periods] = calls.at(-1).queries[1].values.filter(Array.isArray);
  return fields.map((field, i) => ({ field, value: values[i], period: periods[i] }));
}

test("weekStart is the Monday of the UTC ISO week", () => {
  for (const [day, monday] of [["2026-11-22", "2026-11-16"], ["2026-11-16", "2026-11-16"], ["2026-11-23", "2026-11-23"],
    ["2026-11-21", "2026-11-16"], ["2027-01-01", "2026-12-28"], ["2028-03-01", "2028-02-28"]]) {
    assert.equal(weekStart(new Date(`${day}T12:00:00Z`)), monday, day);
  }
  // Late on a Sunday in UTC is still that Sunday, whatever the local time zone says.
  assert.equal(weekStart(new Date("2026-11-22T23:59:59Z")), "2026-11-16");
  assert.equal(weekStart(new Date("2026-11-23T00:00:00Z")), "2026-11-23");
});

test("v5: event row bare per day, any.host and any.fo_version and event.key per ISO week", async () => {
  for (const [now, day, week] of [["2026-11-22T23:59:59Z", "2026-11-22", "2026-11-16"],
    ["2026-11-16T00:00:00Z", "2026-11-16", "2026-11-16"], ["2026-11-23T08:00:00Z", "2026-11-23", "2026-11-23"]]) {
    at(now);
    calls = [];
    assert.equal((await post(v5event("route", { n_tasks: "2-4", duration: "lt1s" }))).status, 204, now);
    assert.deepEqual(storedRows(), [
      { field: "event", value: "route", period: day },
      { field: "any.fo_version", value: "0.2.0", period: week },
      { field: "any.host", value: "codex", period: week },
      { field: "route.ok", value: "true", period: week },
      { field: "route.n_tasks", value: "2-4", period: week },
      { field: "route.duration", value: "lt1s", period: week },
    ], now);
  }
  // A schema 4 event keeps bare fields and the day, as before.
  at("2026-11-22T10:00:00Z");
  await post(event({ fo_version: "0.2.0" }));
  assert.deepEqual(storedRows(), [
    { field: "event", value: "doctor", period: "2026-11-22" },
    { field: "os", value: "darwin", period: "2026-11-22" },
    { field: "fo_version", value: "0.2.0", period: "2026-11-22" },
  ]);
});

test("v5: a key outside event_props is dropped", () => {
  const route = clean(v5event("route", { platform: "darwin-arm64", os: "darwin", python: "3.13plus",
    jev_backend: "off", tasks: 3, n_tasks: "1", schema: 5 }), KEY);
  assert.deepEqual(route, { event: "route", id: "00000000-0000-4000-8000-000000000000", version: 5,
    props: { fo_version: "0.2.0", host: "codex", ok: true, n_tasks: "1" } });
  const setup = clean(v5event("setup", { duration: "lt1s", platform: "darwin-arm64", python: "3.13plus",
    jev_backend: "off", vendors: "claude+codex", mode: "flags" }), KEY);
  assert.deepEqual(setup.props, { fo_version: "0.2.0", host: "codex", ok: true, platform: "darwin-arm64",
    python: "3.13plus", jev_backend: "off", vendors: "claude+codex" });
  // A value outside its enum, or of the wrong type, is dropped too.
  const bad = clean(v5event("route", { n_tasks: 3, duration: "gt60s", ok: "true", host: "laptop" }), KEY);
  assert.deepEqual(bad.props, { fo_version: "0.2.0" });
  // Keys that name object internals are never kept.
  const proto = clean(JSON.parse(JSON.stringify(v5event("route")).replace('"ok":true', '"__proto__":"x","constructor":"y","ok":true')), KEY);
  assert.deepEqual(Object.keys(proto.props), ["fo_version", "host", "ok"]);
});

test("v5: fo_version outside versions.json is stored as other", () => {
  const fv = (v) => clean(v5event("doctor", { fo_version: v }), KEY).props.fo_version;
  assert.deepEqual(VERSIONS, ["0.2.0", "0.2.1", "0.2.2"]);
  assert.equal(fv("0.2.2"), "0.2.2");
  assert.equal(fv("0.2.0"), "0.2.0");
  for (const v of ["0.1.0", "0.1.1", "7.3.2", "acme", "0.1.1+acme", "", "other", "x".repeat(500)]) assert.equal(fv(v), "other", v);
  for (const v of [3, 0.1, null, true, ["0.1.1"], { v: "0.1.1" }]) assert.equal(fv(v), undefined, JSON.stringify(v));
});

test("v4: fo_version 0.1.1+acme is stored as other", () => {
  const fv = (v) => clean(event({ fo_version: v }), KEY).props.fo_version;
  assert.equal(fv("0.2.0"), "0.2.0");
  assert.equal(fv("0.2.2"), "0.2.2");
  for (const v of ["0.1.1+acme", "7.3.2", "acme"]) assert.equal(fv(v), "other", v);
  // A value that fails the frozen v4 pattern is still dropped, not folded.
  for (const v of ["", "vér", "1".repeat(21), 3]) assert.equal(fv(v), undefined, String(v));
});

test("v4 after 2027-05-31 is 400", async () => {
  assert.equal(V4_LAST_DAY, "2027-05-31");
  at("2027-05-31T23:59:59Z");
  assert.equal((await post(event())).status, 204);
  at("2027-06-01T00:00:00Z");
  assert.equal((await post(event())).status, 400);
  assert.equal((await post(v5event("doctor"))).status, 204, "schema 5 is still accepted");
  assert.equal(calls.length, 2);
  // clean() takes the time as an argument too.
  assert.ok(clean(event(), KEY, new Date("2027-05-31T23:59:59Z")));
  assert.equal(clean(event(), KEY, new Date("2027-06-01T00:00:00Z")), null);
  assert.ok(clean(v5event("doctor"), KEY, new Date("2030-01-01T00:00:00Z")));
});

test("config event: 400 under 5, 204 under 4", async () => {
  for (const name of ["config", "telemetry"]) {
    assert.equal((await post({ ...event(), event: `fo_${name}` })).status, 204, name);
    assert.equal((await post(v5event(name))).status, 400, name);
  }
  for (const name of ["plan", "review"]) {
    assert.equal((await post({ ...event(), event: `fo_${name}` })).status, 400, name);
    assert.equal((await post(v5event(name))).status, 204, name);
  }
  assert.equal(calls.length, 4);
});

test("schema 3 and 6 are 400", async () => {
  for (const schema of [3, 6, "4", "5", null, 0, -4, 4.5, "__proto__", "constructor"]) {
    assert.equal((await post(event({ schema }))).status, 400, String(schema));
    assert.equal((await post(v5event("doctor", { schema }))).status, 400, String(schema));
  }
  const noSchema = event();
  delete noSchema.properties.schema;
  assert.equal((await post(noSchema)).status, 400);
  assert.equal(calls.length, 0);
});

test("cap and lock use (period, field)", async () => {
  at("2026-11-22T10:00:00Z");
  await post(v5event("ask", { ask_vendor: "codex" }));
  const { queries } = calls.at(-1);
  const [lock, counts] = queries.map((q) => q.strings.join("$"));
  // The lock key is period || ':' || field, over the same (period, field) pairs the counts get.
  assert.match(lock, /p \|\| ':' \|\| f/);
  assert.match(lock, /unnest\(\$::text\[\], \$::text\[\]\) AS t\(p, f\)/);
  assert.deepEqual(queries[0].values, [
    ["2026-11-22", "2026-11-16", "2026-11-16", "2026-11-16", "2026-11-16"],
    ["event", "any.fo_version", "any.host", "ask.ok", "ask.ask_vendor"],
  ]);
  // The cap counts the values of one (period, field), and a row lands on its own period.
  assert.equal((counts.match(/c\.day = t\.p::date AND c\.field = t\.f/g) || []).length, 2);
  assert.match(counts, /SELECT t\.p::date, t\.f,/);
  assert.match(counts, /unnest\(\$::text\[\], \$::text\[\], \$::text\[\]\) AS t\(f, v, p\)/);
  assert.ok(queries[1].values.includes(MAX_VALUES_PER_FIELD));
  assert.ok(queries[1].values.includes(OVERFLOW));
});

// ---------- real PostgreSQL ----------

const have = (bin) => spawnSync(bin, ["--version"], { encoding: "utf8" }).status === 0;
const PG = have("initdb") && have("pg_ctl") && have("psql");
let dir = null, sock = null;
const port = String(50000 + (process.pid % 10000));

function psql(args, input) {
  const r = spawnSync("psql", ["-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-h", sock, "-p", port,
    "-U", "postgres", "-d", "postgres", ...args], { encoding: "utf8", input });
  if (r.status !== 0) throw new Error(`psql failed: ${r.stderr}`);
  return r.stdout.trim();
}

// Like the Neon driver: $1..$n placeholders, every value sent as text (arrays as array
// literals), types inferred by the server. A transaction runs in one psql session (BEGIN,
// PREPARE and EXECUTE each query, COMMIT) that is its own process, so concurrent requests
// are concurrent sessions. `barrier`, when set, makes each session wait on a shared advisory
// lock before BEGIN (outside the transaction under test), so a test can release them all at once.
const quote = (s) => `'${String(s).replace(/'/g, "''")}'`;
const asText = (v) => Array.isArray(v)
  ? `{${v.map((x) => `"${String(x).replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`).join(",")}}`
  : String(v);
const MARK = "--fo-result--";
let barrier = null;
function runOnPg(queries, opts) {
  const iso = opts?.isolationLevel === "ReadCommitted" ? " ISOLATION LEVEL READ COMMITTED" : opts?.isolationLevel === "RepeatableRead" ? " ISOLATION LEVEL REPEATABLE READ" : "";
  let script = barrier === null ? "" : `SELECT pg_advisory_lock_shared(${barrier});\nSELECT pg_advisory_unlock_shared(${barrier});\n`;
  script += `\\pset format csv\nBEGIN${iso};\n`;
  queries.forEach(({ strings, values }, n) => {
    const text = strings.reduce((acc, s, i) => acc + s + (i < values.length ? `$${i + 1}` : ""), "");
    const args = values.length ? `(${values.map((v) => quote(asText(v))).join(", ")})` : "";
    script += `PREPARE q${n} AS ${text};\n\\echo ${MARK}\nEXECUTE q${n}${args};\n`;
  });
  script += "COMMIT;\n";
  return new Promise((resolve, reject) => {
    const p = spawn("psql", ["-X", "-q", "-v", "ON_ERROR_STOP=1", "-h", sock, "-p", port,
      "-U", "postgres", "-d", "postgres", "-f", "-"], { stdio: ["pipe", "pipe", "pipe"] });
    let out = "", err = "";
    p.stdout.on("data", (d) => { out += d; });
    p.stderr.on("data", (d) => { err += d; });
    p.on("error", reject);
    p.on("close", (code) => {
      if (code !== 0) return reject(new Error(`psql failed: ${err}`));
      // Rows come back as objects; integer-looking cells as numbers (no test value has a comma).
      resolve(out.split(MARK + "\n").slice(1).map((part) => {
        const [head, ...lines] = part.split("\n").filter((l) => l !== "");
        const cols = (head || "").split(",");
        return lines.map((l) => Object.fromEntries(l.split(",").map((v, i) => [cols[i], /^\d+$/.test(v) ? Number(v) : v])));
      }));
    });
    p.stdin.end(script);
  });
}

// Holds an exclusive advisory lock in its own session until release(): every session that
// runOnPg starts while `barrier` is set waits for it.
async function holdBarrier(key) {
  const p = spawn("psql", ["-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-h", sock, "-p", port,
    "-U", "postgres", "-d", "postgres"], { stdio: ["pipe", "pipe", "inherit"] });
  let out = "";
  const held = new Promise((resolve) => p.stdout.on("data", (d) => { out += d; if (out.includes("held")) resolve(); }));
  p.stdin.write(`SELECT pg_advisory_lock(${key});\n\\echo held\n`);
  await held;
  const closed = new Promise((resolve) => p.on("close", resolve));
  return async () => { p.stdin.end(`SELECT pg_advisory_unlock(${key});\n`); await closed; };
}

// Fires `bodies` as concurrent POSTs that all start their transactions at the same moment.
async function concurrentPosts(bodies) {
  const key = 4242;
  const release = await holdBarrier(key);
  barrier = key;
  let pending;
  try {
    pending = bodies.map((b) => post(b));
    const deadline = performance.now() + 60_000;  // not Date: the tests mock Date
    for (;;) {  // wait until every session waits on the barrier
      const waiting = Number(psql(["-c", `SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = ${key} AND NOT granted`]));
      if (waiting === bodies.length) break;
      if (performance.now() > deadline) throw new Error(`only ${waiting} of ${bodies.length} sessions reached the barrier`);
      await new Promise((r) => setTimeout(r, 50));
    }
  } finally {
    barrier = null;
    await release();
  }
  return (await Promise.all(pending)).map((r) => r.status);
}

before(() => {
  if (!PG) return;
  // A Unix socket path must stay under about 100 bytes; a long TMPDIR falls back to /tmp.
  dir = mkdtempSync(join(tmpdir().length > 60 ? "/tmp" : tmpdir(), "fo-pg-"));
  sock = dir;
  const init = spawnSync("initdb", ["-D", join(dir, "data"), "-U", "postgres", "--auth=trust", "-E", "UTF8",
    "--no-locale"], { encoding: "utf8" });
  assert.equal(init.status, 0, init.stderr);
  const start = spawnSync("pg_ctl", ["-D", join(dir, "data"), "-w", "-l", join(dir, "log"), "-o",
    `-k ${sock} -p ${port} -c listen_addresses= -c max_connections=200`, "start"], { encoding: "utf8" });
  assert.equal(start.status, 0, start.stderr);
  psql(["-f", new URL("../schema.sql", import.meta.url).pathname]);
});

after(() => {
  if (!dir) return;
  spawnSync("pg_ctl", ["-D", join(dir, "data"), "-m", "immediate", "stop"], { encoding: "utf8" });
  rmSync(dir, { recursive: true, force: true });
});

test("real PostgreSQL: made-up values cannot grow a field past the cap", { skip: !PG && "no local PostgreSQL" }, async () => {
  mode = "pg";
  psql(["-c", "TRUNCATE fo_counts, fo_budget"]);
  const extra = 25;
  for (let i = 0; i < MAX_VALUES_PER_FIELD + extra; i++) {
    const res = await post(event({ python: `9.${i}` }));
    assert.equal(res.status, 204);
  }
  // A value seen before the cap keeps counting under its own name.
  assert.equal((await post(event({ python: "9.0" }))).status, 204);
  const day = new Date().toISOString().slice(0, 10);
  const rows = psql(["-c", `SELECT count(*) FROM fo_counts WHERE day = '${day}' AND field = 'python'`]);
  assert.equal(Number(rows), MAX_VALUES_PER_FIELD + 1);  // the cap plus the overflow row
  assert.equal(Number(psql(["-c", `SELECT n FROM fo_counts WHERE field = 'python' AND value = '${OVERFLOW}'`])), extra);
  assert.equal(Number(psql(["-c", "SELECT n FROM fo_counts WHERE field = 'python' AND value = '9.0'"])), 2);
  // Every admitted event still counts once, and capped fields do not touch other fields.
  const total = MAX_VALUES_PER_FIELD + extra + 1;
  assert.equal(Number(psql(["-c", "SELECT n FROM fo_counts WHERE field = 'event' AND value = 'doctor'"])), total);
  assert.equal(Number(psql(["-c", "SELECT n FROM fo_counts WHERE field = 'os' AND value = 'darwin'"])), total);
  assert.equal(Number(psql(["-c", "SELECT sum(n) FROM fo_budget"])), total);
});

test("real PostgreSQL: stats lists budget use for the last 48 hours, oldest first", { skip: !PG && "no local PostgreSQL" }, async () => {
  mode = "pg";
  psql(["-c", "TRUNCATE fo_counts, fo_budget"]);
  // Rows 0, 1, 47, 48 and 72 hours old, made by the server clock; n = the age, 2000 = saturated.
  psql(["-c", `INSERT INTO fo_budget (hour, n) SELECT to_char((now() AT TIME ZONE 'utc') - make_interval(hours => h), 'YYYY-MM-DD"T"HH24'),
    CASE WHEN h = 1 THEN 2000 ELSE h END FROM unnest('{0,1,47,48,72}'::int[]) AS h`]);
  const want = (age) => psql(["-c", `SELECT to_char((now() AT TIME ZONE 'utc') - make_interval(hours => ${age}), 'YYYY-MM-DD"T"HH24')`]);
  process.env.STATS_TOKEN = "pg-stats-token";
  const res = await stats.GET(new Request("https://collector.test/api/stats", { headers: { authorization: "Bearer pg-stats-token" } }));
  assert.equal(res.status, 200);
  const { budget } = await res.json();
  assert.equal(budget.per_hour, 2000);
  assert.deepEqual(budget.hours, [
    { hour: want(47), n: 47, saturated: false },
    { hour: want(1), n: 2000, saturated: true },
    { hour: want(0), n: 0, saturated: false },
  ]);
});

test("real PostgreSQL: 64 concurrent new values at 99 end with exactly 100 values plus (overflow)", { skip: !PG && "no local PostgreSQL" }, async () => {
  mode = "pg";
  psql(["-c", "TRUNCATE fo_counts, fo_budget"]);
  const day = new Date().toISOString().slice(0, 10);
  psql(["-c", `INSERT INTO fo_counts (day, field, value, n)
    SELECT '${day}'::date, 'python', '8.8.' || i, 1 FROM generate_series(1, ${MAX_VALUES_PER_FIELD - 1}) AS i`]);
  const n = 64;
  const statuses = await concurrentPosts(Array.from({ length: n }, (_, i) => event({ python: `7.7.${i}` })));
  assert.deepEqual(statuses, Array(n).fill(204));
  const count = (where) => Number(psql(["-c", `SELECT count(*) FROM fo_counts WHERE day = '${day}' AND field = 'python' AND ${where}`]));
  assert.equal(count(`value <> '${OVERFLOW}'`), MAX_VALUES_PER_FIELD, "ordinary python values");
  assert.equal(count(`value = '${OVERFLOW}'`), 1);
  assert.equal(Number(psql(["-c", `SELECT n FROM fo_counts WHERE day = '${day}' AND field = 'python' AND value = '${OVERFLOW}'`])), n - 1);
  assert.equal(Number(psql(["-c", `SELECT sum(n) FROM fo_counts WHERE day = '${day}' AND field = 'python' AND value LIKE '7.7.%'`])), 1);
  // Every event counted once in the other fields.
  assert.equal(Number(psql(["-c", "SELECT n FROM fo_counts WHERE field = 'event' AND value = 'doctor'"])), n);
  assert.equal(Number(psql(["-c", "SELECT sum(n) FROM fo_budget"])), n);
});

test("real PostgreSQL: v5 rows land on the Monday date", { skip: !PG && "no local PostgreSQL" }, async () => {
  mode = "pg";
  psql(["-c", "TRUNCATE fo_counts, fo_budget"]);
  at("2026-11-22T10:00:00Z");  // a Sunday
  assert.equal((await post(v5event("route", { n_tasks: "1" }))).status, 204);
  at("2026-11-16T09:00:00Z");  // the Monday of the same week
  assert.equal((await post(v5event("route", { n_tasks: "1" }))).status, 204);
  at("2026-11-23T09:00:00Z");  // the next Monday
  assert.equal((await post(v5event("route", { n_tasks: "1" }))).status, 204);
  const rows = psql(["-c", "SELECT to_char(day, 'YYYY-MM-DD'), field, value, n FROM fo_counts ORDER BY day, field"]);
  assert.deepEqual(rows.split("\n"), [
    "2026-11-16|any.fo_version|0.2.0|2",
    "2026-11-16|any.host|codex|2",
    "2026-11-16|event|route|1",
    "2026-11-16|route.n_tasks|1|2",
    "2026-11-16|route.ok|true|2",
    "2026-11-22|event|route|1",
    "2026-11-23|any.fo_version|0.2.0|1",
    "2026-11-23|any.host|codex|1",
    "2026-11-23|event|route|1",
    "2026-11-23|route.n_tasks|1|1",
    "2026-11-23|route.ok|true|1",
  ]);
});

test("real PostgreSQL: stats sums bare rows by day and dotted rows by whole weeks", { skip: !PG && "no local PostgreSQL" }, async () => {
  mode = "pg";
  psql(["-c", "TRUNCATE fo_counts, fo_budget"]);
  // stats.js reads the JS clock for weeks_from and the database clock for the day window: use the
  // real time for both.
  mock.timers.setTime(Math.round(performance.timeOrigin + performance.now()));
  const DAY = 86400000, today = Date.now();
  const iso = (ms) => new Date(ms).toISOString().slice(0, 10);
  const first = weekStart(new Date(today - 6 * DAY));  // days=7
  const rows = [["event", "route", iso(today), 1], ["event", "route", iso(today - 7 * DAY), 100],
    ["os", "darwin", iso(today - 6 * DAY), 2], ["route.ok", "true", first, 3],
    ["route.ok", "true", iso(Date.parse(first) - 7 * DAY), 100], ["any.host", "codex", first, 4]];
  psql(["-c", "INSERT INTO fo_counts (day, field, value, n) VALUES " +
    rows.map(([f, v, d, n]) => `('${d}', '${f}', '${v}', ${n})`).join(", ")]);
  process.env.STATS_TOKEN = "pg-stats-token";
  const get = (q) => stats.GET(new Request(`https://collector.test/api/stats${q}`, { headers: { authorization: "Bearer pg-stats-token" } }));
  const body = await (await get("?days=7")).json();
  assert.equal(body.weeks_from, first);
  assert.deepEqual(body.counts, { event: { route: 1 }, os: { darwin: 2 } });
  assert.equal(body.events, 1);
  assert.deepEqual(body.by_event, { any: { host: { codex: 4 } }, route: { ok: { true: 3 } } });
  const week = await (await get("?days=7&field=route.ok")).json();
  assert.deepEqual(week.field_series, [{ period: first, counts: { true: 3 } }]);
  assert.equal(week.period, "week");
  const day = await (await get("?days=7&field=event")).json();
  assert.deepEqual(day.field_series, [{ period: iso(today), counts: { route: 1 } }]);
  assert.equal(day.period, "day");
});

test("real PostgreSQL: 64 concurrent events with 10 left in the hourly budget admit exactly 10", { skip: !PG && "no local PostgreSQL" }, async () => {
  mode = "pg";
  psql(["-c", "TRUNCATE fo_counts, fo_budget"]);
  // A pinned hour: this test leaves the instance's "hour full" mark on it, not on the real hour.
  at("2027-03-01T07:10:00Z");
  psql(["-c", `INSERT INTO fo_budget (hour, n) VALUES ('2027-03-01T07', ${BUDGET_PER_HOUR - 10})`]);
  const n = 64;
  const statuses = await concurrentPosts(Array.from({ length: n }, () => event()));
  assert.equal(statuses.filter((s) => s === 204).length, 10);
  assert.equal(statuses.filter((s) => s === 429).length, n - 10);
  assert.equal(Number(psql(["-c", "SELECT n FROM fo_budget WHERE hour = '2027-03-01T07'"])), BUDGET_PER_HOUR);
  assert.equal(Number(psql(["-c", "SELECT n FROM fo_counts WHERE day = '2027-03-01' AND field = 'event' AND value = 'doctor'"])), 10);
});

test("real PostgreSQL: prune keeps a week until its last day is past the retention, and stats covers what is kept", { skip: !PG && "no local PostgreSQL" }, async () => {
  mode = "pg";
  psql(["-c", "TRUNCATE fo_counts, fo_budget"]);
  // prune.js reads the database clock and stats.js the JS clock for weeks_from: use the real time.
  mock.timers.setTime(Math.round(performance.timeOrigin + performance.now()));
  const DAY = 86400000;
  const today = psql(["-c", "SELECT to_char((now() AT TIME ZONE 'utc')::date, 'YYYY-MM-DD')"]);
  const ms = Date.parse(today + "T00:00:00Z");
  const iso = (t) => new Date(t).toISOString().slice(0, 10);
  const ago = (n) => iso(ms - n * DAY);
  // The window of days=365 starts on today - 364; its weekly rows start on that day's Monday.
  const weeksFrom = weekStart(new Date(ms - 364 * DAY));
  const before = iso(Date.parse(weeksFrom) - 7 * DAY);
  // Day rows: kept while day > today - 365. Week rows (dotted, dated at their Monday): kept while
  // the last day of the week (Monday + 6) is > today - 365, so up to 371 days after the Monday.
  const rows = [["event", "d364", ago(364)], ["event", "d365", ago(365)],
    ["route.ok", "w359", ago(359)], ["route.ok", "w365", ago(365)], ["route.ok", "w370", ago(370)],
    ["route.ok", "w371", ago(371)], ["any.host", "from", weeksFrom], ["any.host", "before", before]];
  psql(["-c", "INSERT INTO fo_counts (day, field, value, n) VALUES " +
    rows.map(([f, v, d]) => `('${d}', '${f}', '${v}', 1)`).join(", ")]);
  process.env.CRON_SECRET = "pg-cron-secret";
  const res = await prune.GET(new Request("https://collector.test/api/prune", { headers: { authorization: "Bearer pg-cron-secret" } }));
  assert.equal(res.status, 200);
  const left = psql(["-c", "SELECT value FROM fo_counts ORDER BY value"]).split("\n");
  assert.deepEqual(left, ["d364", "from", "w359", "w365", "w370"]);
  // The advertised weekly window holds exactly the weeks that are kept: its first week is still
  // there, and the week before it is gone.
  process.env.STATS_TOKEN = "pg-stats-token";
  const body = await (await stats.GET(new Request("https://collector.test/api/stats?days=365",
    { headers: { authorization: "Bearer pg-stats-token" } }))).json();
  assert.equal(body.days, 365);
  assert.equal(body.weeks_from, weeksFrom);
  assert.deepEqual(body.by_event.any, { host: { from: 1 } });
  assert.deepEqual(body.counts, { event: { d364: 1 } });
});
