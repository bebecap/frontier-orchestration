// node --test : static checks on the dashboard files and the headers that protect them.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const FILES = ["../public/index.html", "../public/dashboard.js", "../public/dashboard.css"];

test("no markup sinks and no code from strings", () => {
  // Field values are untrusted: they may reach the page only as text.
  const banned = [/\binnerHTML\b/, /\bouterHTML\b/, /\binsertAdjacentHTML\b/, /\bdocument\.write(ln)?\b/,
    /\beval\s*\(/, /\bnew\s+Function\b/, /\bFunction\s*\(/, /\bsetTimeout\s*\(\s*["'`]/, /\bsetInterval\s*\(\s*["'`]/,
    /\bcreateContextualFragment\b/, /\bDOMParser\b/, /\bsrcdoc\b/, /javascript:/i];
  for (const f of FILES) {
    const src = read(f);
    for (const re of banned) assert.doesNotMatch(src, re, `${f} matches ${re}`);
  }
});

test("no external URL: no CDN, no web font, no third-party request", () => {
  for (const f of FILES) {
    assert.doesNotMatch(read(f), /https?:\/\//i, f);
    assert.doesNotMatch(read(f), /@import|url\(\s*["']?\/\//i, f);
  }
});

test("the CSP holds: no inline script, inline style or inline handler", () => {
  const html = read("../public/index.html");
  const scripts = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)];
  assert.equal(scripts.length, 1);
  assert.match(scripts[0][1], /\bsrc="dashboard\.js"/);
  assert.equal(scripts[0][2].trim(), "");
  assert.doesNotMatch(html, /<style\b/i);
  assert.doesNotMatch(html, /\sstyle\s*=/i);
  assert.doesNotMatch(html, /\son[a-z]+\s*=/i);
  assert.match(html, /<link rel="stylesheet" href="dashboard\.css">/);
  // The JS sets no style attribute either (that is an inline style under the CSP).
  assert.doesNotMatch(read("../public/dashboard.js"), /setAttribute\(\s*["']style["']|\.style\b|\.cssText\b/);
});

test("the token stays in sessionStorage and never in the URL", () => {
  const js = read("../public/dashboard.js");
  assert.doesNotMatch(js, /localStorage|indexedDB|document\.cookie/);
  assert.match(js, /sessionStorage\.setItem/);
  assert.match(js, /Authorization: "Bearer " \+/);
  const fetches = [...js.matchAll(/fetch\(([^,]+),/g)].map((m) => m[1].trim());
  assert.deepEqual(fetches, ['"/api/stats?days=" + days']);
  assert.doesNotMatch(js, /location\.(href|search|hash)\s*=|history\.(push|replace)State/);
  const html = read("../public/index.html");
  assert.match(html, /<input id="token" type="password"/);
  // No password-manager save prompt for the stats token.
  assert.match(html, /<input id="token"[^>]*\bautocomplete="one-time-code"/);
  assert.match(html, /<button type="submit" id="show">/);
  assert.doesNotMatch(html, /<form[^>]*\b(action|method)=/i);
});

test("light and dark mode, and a narrow layout", () => {
  const css = read("../public/dashboard.css");
  assert.match(css, /@media \(prefers-color-scheme: dark\)/);
  assert.match(css, /@media \(max-width: 480px\)/);
  assert.match(read("../public/index.html"), /<meta name="viewport" content="width=device-width, initial-scale=1">/);
});

test("vercel.json keeps region and cron, and sends the security headers", () => {
  const v = JSON.parse(read("../vercel.json"));
  assert.deepEqual(v.regions, ["fra1"]);
  assert.deepEqual(v.crons, [{ path: "/api/prune", schedule: "0 3 * * *" }]);
  assert.equal(v.outputDirectory, "public");
  const all = v.headers.find((h) => h.source === "/(.*)");
  assert.ok(all, "headers for every path");
  const got = Object.fromEntries(all.headers.map((h) => [h.key, h.value]));
  assert.deepEqual(got, {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
  });
});

test("vercel.json caps every function at 10 seconds", () => {
  const v = JSON.parse(read("../vercel.json"));
  assert.deepEqual(v.functions, { "api/*.js": { maxDuration: 10 } });
});

test("the page has the write budget section, and saturated hours have their own style", () => {
  const html = read("../public/index.html");
  assert.match(html, /<h2>Write budget \(last 48 h\)<\/h2>/);
  assert.match(html, /<p id="budget-note"[^>]*><\/p>/);
  assert.match(html, /<div id="budget"><\/div>/);
  assert.match(read("../public/dashboard.css"), /\.saturated\b[^{]*\{/);
});

// ---------- the "By command" section: tile math and untrusted names ----------
// A small fake DOM runs the real dashboard.js (test/dashboard-token.test.js has the full one).
import vm from "node:vm";

class Node_ {
  constructor(tag, id) {
    Object.assign(this, { tagName: tag, id, children: [], attrs: {}, listeners: {}, hidden: false,
      disabled: false, value: "", textContent: "", className: "", namespaceURI: "urn:fake-svg", clientWidth: 600 });
  }
  get firstChild() { return this.children[0] || null; }
  appendChild(c) { this.children.push(c); return c; }
  removeChild(c) { this.children.splice(this.children.indexOf(c), 1); return c; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  addEventListener(t, fn) { (this.listeners[t] ||= []).push(fn); }
  focus() {}
}
const PAGE_IDS = [...read("../public/index.html").matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]);

async function renderStats(data) {
  const byId = {}, made = [];
  const make = (tag, id) => { const n = new Node_(tag, id); made.push(n); if (id) byId[id] = n; return n; };
  for (const id of PAGE_IDS) make("div", id);
  const doc = {
    getElementById: (id) => byId[id] || null,
    querySelectorAll: () => [],
    createElement: (tag) => make(tag),
    createElementNS: (_ns, tag) => make(tag),
    createTextNode: (text) => ({ textContent: String(text) }),
  };
  const store = new Map([["fo.stats.token", "tok"]]);
  const sessionStorage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k) };
  let done;
  const fetched = new Promise((r) => { done = r; });
  const fetch = () => { done(); return Promise.resolve({ status: 200, ok: true, json: async () => data }); };
  vm.runInNewContext(read("../public/dashboard.js"), { document: doc, sessionStorage, fetch,
    window: { addEventListener() {} }, setTimeout, clearTimeout, console });
  await fetched;
  for (let i = 0; i < 5; i++) await new Promise((r) => setImmediate(r));
  return { byId, made };
}
const textOf = (n) => (n.textContent || "") + (n.children || []).map(textOf).join("");
const tileValues = (byId) => Object.fromEntries(byId.tiles.children.map((t) =>
  [t.attrs["data-tile"], t.children.map((c) => c.textContent)]));

// Routes that failed send no success-only field, so each share uses its own field's sum. Schema 4
// rows (bare "tasks", "os") never reach a tile.
const FIXTURE = {
  days: 7, events: 26, weeks_from: "2026-11-16",
  counts: { event: { route: 10, setup: 3, review: 4, plan: 5, lessons: 4 }, tasks: { 3: 2 }, os: { darwin: 9 } },
  series: [], fields: ["event", "tasks", "os"],
  by_event: {
    any: { host: { codex: 20 } },
    route: {
      ok: { true: 8, false: 2 }, error_kind: { none: 8, jev_network: 2 },
      n_tasks: { demo: 2, 1: 6, "2-4": 2 },
      n_escalate: { 0: 6, "1plus": 2 }, n_reject: { 0: 8 },
      n_review_tests: { 0: 4, "1plus": 4 }, n_review_one: { "1plus": 8 },
    },
    review: { n_no_verdict: { 0: 3, 1: 1 } },
    plan: { plan_refusal: { none: 2, cycle: 2, several: 1 } },
    lessons: { slowest_stage: { none: 5, review: 2, write: 1 } },
  },
};

test("tiles from a fixture with failed routes and v4 rows give exact values", async () => {
  const { byId } = await renderStats(FIXTURE);
  assert.deepEqual(tileValues(byId), {
    setups: ["Setups", "3", ""],
    escalate: ["Routes with an escalation", "25%", ""],
    reject: ["Routes with a reject", "0%", ""],
    "tier-tests": ["Routes with a tests-tier task", "50%", ""],
    "tier-one": ["Routes with a one-reviewer task", "100%", ""],
    "tier-two": ["Routes with a two-reviewer task", "-", ""],
    demo: ["Demo routes", "20%", ""],
    "no-verdict": ["Reviews with no verdict", "25%", ""],
    "plans-refused": ["Plans refused", "60%", "most often: cycle"],
    "slowest-stage": ["Most common slowest stage", "review", ""],
  });
  assert.equal(byId["weeks-from"].textContent, "weeks from 2026-11-16");
  // Nothing at all: every tile is "-".
  const empty = await renderStats({ ...FIXTURE, counts: { event: { route: 1 } }, by_event: {} });
  for (const [name, [, value]] of Object.entries(tileValues(empty.byId))) assert.equal(value, "-", name);
});

test("hostile event and value names render as text", async () => {
  const evil = "<img src=x onerror=alert(1)>";
  const data = JSON.parse(JSON.stringify({ ...FIXTURE,
    weeks_from: "<b>2026</b>",
    by_event: {
      [evil]: { "<b>k</b>": { "<script>x</script>": 3 } },
      route: { n_escalate: { "<i>0</i>": 1 } },
      plan: { plan_refusal: { "<u>kind</u>": 2 } },
      lessons: { slowest_stage: { "<s>stage</s>": 2 } },
      odd: { a: "x", b: [1, 2], c: { v: "NaN" } },
      __proto__x: null,
    } }).replace('"odd"', '"__proto__":{"k":{"v":1}},"odd"'));
  const { byId, made } = await renderStats(data);
  for (const tag of ["img", "b", "script", "i", "u", "s"]) {
    assert.equal(made.filter((n) => n.tagName === tag).length, 0, `no <${tag}> element`);
  }
  const text = textOf(byId["by-event"]) + textOf(byId.tiles) + byId["weeks-from"].textContent;
  for (const s of [evil, "<b>k</b>", "<script>x</script>", "<u>kind</u>", "<s>stage</s>", "<b>2026</b>", "__proto__"]) {
    assert.ok(text.includes(s), `${s} shown as text`);
  }
});

test("the Fields heading is hidden when no bare field other than event has rows", async () => {
  assert.ok(PAGE_IDS.includes("fields-head"), "the Fields heading has an id");
  // Schema 5 only: the one bare field is "event", which has its own card, so Fields is empty.
  const v5 = await renderStats({ ...FIXTURE, counts: { event: { route: 10 } }, fields: ["event"] });
  assert.equal(v5.byId.fields.children.length, 0);
  assert.equal(v5.byId["fields-head"].hidden, true);
  assert.equal(v5.byId.fields.hidden, true);
  // A field with no counted row draws no card either.
  const zero = await renderStats({ ...FIXTURE, counts: { event: { route: 10 }, os: { darwin: 0 } }, fields: ["event", "os"] });
  assert.equal(zero.byId.fields.children.length, 0);
  assert.equal(zero.byId["fields-head"].hidden, true);
  // Schema 4 rows: the heading and one card per field.
  const v4 = await renderStats(FIXTURE);
  assert.equal(v4.byId.fields.children.length, 2);
  assert.equal(v4.byId["fields-head"].hidden, false);
  assert.equal(v4.byId.fields.hidden, false);
});
