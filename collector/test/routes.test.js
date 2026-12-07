// node --test --experimental-test-module-mocks
// Every handler answers only on its exact path. Vercel also sends /api/e/, /api/e.js and the
// like to the same function, and a Firewall rule that matches the exact path does not cover them.
import { test, mock, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import schemaV4 from "../schema.json" with { type: "json" };
import schemaV5 from "../schema-v5.json" with { type: "json" };
import versionsFile from "../versions.json" with { type: "json" };

assert.equal(typeof mock.module, "function",
  "run with: node --test --experimental-test-module-mocks (node >= 22.3)");

let calls = [];
function fakeSql(strings, ...values) {
  calls.push({ text: strings.join("$"), values });
  return Promise.resolve(strings.join("$").includes("admitted") ? [{ admitted: 1 }] : []);
}
// /api/e sends its two statements as one transaction (sql.transaction, as in the Neon driver).
fakeSql.transaction = (queries) => Promise.all(queries);
mock.module(new URL("../api/_db.js", import.meta.url).href, { namedExports: { db: () => fakeSql } });
const e = await import("../api/e.js");
const stats = await import("../api/stats.js");
const prune = await import("../api/prune.js");

const KEY = "test-public-key", STATS = "test-stats-token", CRON = "test-cron-secret";
const BASE = "https://collector.test";
const EVENT = JSON.stringify({
  api_key: KEY, event: "fo_doctor", distinct_id: "00000000-0000-4000-8000-000000000000",
  properties: { schema: 4, os: "darwin" }, timestamp: "2026-11-16T00:00:00Z",
});
const postE = (path, type = "application/json") => e.POST(new Request(BASE + path, {
  method: "POST", headers: { "content-type": type }, body: EVENT,
}));
const get = (handler, path, token) =>
  handler.GET(new Request(BASE + path, { headers: token ? { authorization: `Bearer ${token}` } : {} }));

beforeEach(() => {
  process.env.FO_PUBLIC_KEY = KEY;
  process.env.STATS_TOKEN = STATS;
  process.env.CRON_SECRET = CRON;
  calls = [];
});

const E_ALIASES = ["/api/e/", "/api/e.js", "/api/e/x", "/API/e", "/api/E", "/api/e.js/", "/api/%65"];

test("POST /api/e: an alias path is 404 with an empty body and no database call", async () => {
  for (const path of E_ALIASES) {
    const res = await postE(path);
    assert.equal(res.status, 404, path);
    assert.equal(await res.text(), "", path);
  }
  assert.equal(calls.length, 0);
});

test("POST /api/e: the path check runs before the content type and size checks", async () => {
  assert.equal((await postE("/api/e/", "text/plain")).status, 404);
  const big = await e.POST(new Request(BASE + "/api/e.js", {
    method: "POST", headers: { "content-type": "application/json", "content-length": "9000" }, body: EVENT,
  }));
  assert.equal(big.status, 404);
  assert.equal(calls.length, 0);
});

test("GET /api/e: an alias path is 404 with an empty body", async () => {
  for (const path of E_ALIASES) {
    const res = await get(e, path);
    assert.equal(res.status, 404, path);
    assert.equal(await res.text(), "", path);
  }
});

test("GET /api/stats: an alias path is 404 with no-store, before auth and with no database call", async () => {
  for (const path of ["/api/stats/", "/api/stats.js", "/api/stats/x", "/API/stats", "/api/stats.js?days=7"]) {
    for (const token of [STATS, null]) {
      const res = await get(stats, path, token);
      assert.equal(res.status, 404, `${path} ${token}`);
      assert.equal(res.headers.get("cache-control"), "no-store", path);
      assert.equal(await res.text(), "", path);
    }
  }
  assert.equal(calls.length, 0);
});

test("GET /api/prune: an alias path is 404, before auth and with no database call", async () => {
  for (const path of ["/api/prune/", "/api/prune.js", "/api/prune/x", "/API/prune"]) {
    for (const token of [CRON, null]) {
      const res = await get(prune, path, token);
      assert.equal(res.status, 404, `${path} ${token}`);
      assert.equal(await res.text(), "", path);
    }
  }
  assert.equal(calls.length, 0);
});

test("the exact paths still work, with or without a query string", async () => {
  assert.equal((await postE("/api/e")).status, 204);
  assert.equal((await postE("/api/e?x=1")).status, 204);
  assert.equal((await postE("/api/e", "text/plain")).status, 415);
  assert.equal((await get(e, "/api/e")).status, 200);
  assert.equal((await get(stats, "/api/stats?days=7", STATS)).status, 200);
  assert.equal((await get(stats, "/api/stats")).status, 401);
  assert.equal((await get(prune, "/api/prune", CRON)).status, 200);
  assert.equal((await get(prune, "/api/prune")).status, 401);
});

// The same full pins as tests/test_collector_schema.py. A schema file is immutable: a changed
// allowlist is a new schema-v<N>.json with a new pin, never an edit of a pinned file.
const PINS = {
  4: "d87f730eaeb6d488f07a26c0ac379c2a8acc29abf2444e35ac9a6b3ccce0726d",
  5: "bf74b4fd1032bead013dd612be42f42c1566b105d985c6608ed9e62ce1f1d396",
};

test("GET /api/e banner lists both digests, the v4 last day and the version list", async () => {
  const sha = (o) => createHash("sha256").update(JSON.stringify(o), "utf8").digest("hex");
  assert.equal(sha(schemaV4), PINS[4], "collector/schema.json changed");
  assert.equal(sha(schemaV5), PINS[5], "collector/schema-v5.json changed");
  const { digest } = await import("../api/_schema.js");
  assert.equal(digest(4), PINS[4].slice(0, 16));
  assert.equal(digest(5), PINS[5].slice(0, 16));
  const res = await get(e, "/api/e");
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("content-type"), "text/plain");
  const text = await res.text();
  assert.equal(text, "frontier-orchestration telemetry collector. POST only. Accepts schema " +
    `4 (sha256:${PINS[4].slice(0, 16)}), 5 (sha256:${PINS[5].slice(0, 16)}). Schema 4 until 2027-05-31. ` +
    `fo_version list: ${versionsFile.versions.join(", ")}. See PRIVACY.md.\n`);
  // The text of the design, word for word, for the version list that release 0.2.1 ships.
  if (versionsFile.versions.join() === "0.1.1,0.2.0,0.2.1") {
    assert.equal(text, "frontier-orchestration telemetry collector. POST only. Accepts schema 4 (sha256:d87f730eaeb6d488), 5 (sha256:bf74b4fd1032bead). Schema 4 until 2027-05-31. fo_version list: 0.1.1, 0.2.0, 0.2.1. See PRIVACY.md.\n");
  }
});
