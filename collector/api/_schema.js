// The allowlists, one immutable file per schema version, shared with the client.
// collector/schema.json is the frozen schema 4 file (historical name). Each later schema N is
// collector/schema-v<N>.json. A changed allowlist is a new N: a pinned file never changes
// (tests/test_collector_schema.py and test/routes.test.js pin the canonical sha256 of each file).
// collector/versions.json is the closed list of fo_version values that are stored as they are;
// any other version string is stored as "other". It is mutable, and holds at most 3 versions.
import { createHash } from "node:crypto";
import schemaV4 from "../schema.json" with { type: "json" };
import schemaV5 from "../schema-v5.json" with { type: "json" };
import versionsFile from "../versions.json" with { type: "json" };

export const SCHEMAS = Object.freeze({ 4: schemaV4, 5: schemaV5 });
// Schema 4 events are accepted up to and including this UTC day, then they are a 400.
export const V4_LAST_DAY = "2027-05-31";
export const VERSIONS = Object.freeze([...versionsFile.versions]);
// No stored value of a release field can be anything else: a version outside VERSIONS becomes this.
export const OTHER_VERSION = "other";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const has = (obj, key) => Object.hasOwn(obj, key);

// The canonical digest of a schema file: sha256 of JSON.stringify of the parsed file. Python's
// json.dumps(obj, separators=(",", ":"), ensure_ascii=False) gives the same bytes for these files
// (printable ASCII, no integer-like key; tests/test_collector_schema.py checks that).
const DIGESTS = Object.fromEntries(Object.entries(SCHEMAS).map(([n, s]) =>
  [n, createHash("sha256").update(JSON.stringify(s), "utf8").digest("hex")]));
// The first 16 hex characters of the digest of schema n, as the GET /api/e banner prints them.
export function digest(n) {
  return has(DIGESTS, n) ? DIGESTS[n].slice(0, 16) : null;
}

// Per schema: the string patterns compiled once, and the group of each allowlisted key.
const COMPILED = Object.fromEntries(Object.entries(SCHEMAS).map(([n, s]) => [n, {
  strings: Object.fromEntries(Object.entries(s.strings).map(([k, v]) => [k, new RegExp(v)])),
  releases: s.releases || [],
  unscoped: s.unscoped || [],
}]));

// A stored release value: a version in versions.json stays, any other version string is "other".
const fold = (v) => (VERSIONS.includes(v) ? v : OTHER_VERSION);

// The value to keep for key k under schema s, or undefined to drop the key.
function keep(s, c, k, v) {
  if (c.releases.includes(k)) return typeof v === "string" ? fold(v) : undefined;  // schema 5 and later
  if (has(s.enums, k)) return s.enums[k].includes(v) ? v : undefined;
  if (s.ints.includes(k)) return Number.isInteger(v) && v >= 0 && v <= 10000 ? v : undefined;
  if (s.bools.includes(k)) return typeof v === "boolean" ? v : undefined;
  if (s.via_keys.includes(k)) return s.via.includes(v) ? v : undefined;
  if (has(c.strings, k)) return typeof v === "string" && c.strings[k].test(v) ? v : undefined;
  return undefined;
}

// The UTC day of a Date, as "YYYY-MM-DD".
export function utcDay(date) {
  return date.toISOString().slice(0, 10);
}

// The Monday of the UTC ISO week of a Date, as "YYYY-MM-DD".
export function weekStart(date) {
  const day = Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate());
  const sinceMonday = (new Date(day).getUTCDay() + 6) % 7;
  return new Date(day - sinceMonday * 86400000).toISOString().slice(0, 10);
}

// Returns the cleaned event {event, id, props, version}, or null when the request is not a valid
// event. `now` decides whether schema 4 is still accepted.
export function clean(body, publicKey, now = new Date()) {
  if (!body || typeof body !== "object" || Array.isArray(body)) return null;
  if (!publicKey || body.api_key !== publicKey) return null;
  if (typeof body.event !== "string" || !body.event.startsWith("fo_")) return null;
  if (typeof body.distinct_id !== "string" || !UUID.test(body.distinct_id)) return null;
  const p = body.properties;
  if (!p || typeof p !== "object" || Array.isArray(p)) return null;
  const version = p.schema;
  if (!Number.isInteger(version) || !has(SCHEMAS, version)) return null;  // schema 3, 6, "4": 400
  if (version === 4 && utcDay(now) > V4_LAST_DAY) return null;
  const s = SCHEMAS[version], c = COMPILED[version];
  const event = body.event.slice(3);
  if (!s.events.includes(event)) return null;
  // Schema 5 and later: a key outside the event's own list is dropped (fail closed).
  const allowed = s.event_props ? (has(s.event_props, event) ? s.event_props[event] : []) : null;
  const props = {};
  for (const [k, v] of Object.entries(p)) {
    if (allowed && !allowed.includes(k)) continue;
    let kept = keep(s, c, k, v);
    // Schema 4 kept any fo_version that matched its pattern. It is folded the same way as in
    // schema 5, so a fork build such as "0.1.1+acme" is stored as "other".
    if (kept !== undefined && k === "fo_version") kept = fold(kept);
    if (kept !== undefined) props[k] = kept;
  }
  return { event, id: body.distinct_id, props, version };
}

// The counter rows of a cleaned event: [{field, value, period}], period as "YYYY-MM-DD".
// Schema 4: every row is a bare field on the UTC day (as before).
// Schema 5: the "event" row is bare on the UTC day. Every other row is per UTC ISO week (its
// Monday): "any.<key>" for a key that is the same on every event (host, fo_version), else
// "<event>.<key>". So a dotted field name always means a week row.
export function rowsFor(ev, now = new Date()) {
  const day = utcDay(now);
  const rows = [{ field: "event", value: ev.event, period: day }];
  if (ev.version === 4) {
    for (const [k, v] of Object.entries(ev.props)) rows.push({ field: k, value: String(v), period: day });
    return rows;
  }
  const week = weekStart(now);
  const unscoped = COMPILED[ev.version].unscoped;
  for (const [k, v] of Object.entries(ev.props)) {
    rows.push({ field: unscoped.includes(k) ? `any.${k}` : `${ev.event}.${k}`, value: String(v), period: week });
  }
  return rows;
}

// The field names that GET /api/stats?field= accepts: the names that can be stored, and no other.
// "event"; every bare schema 4 field; "<event>.<key>" for a schema 5 event and one of its own keys
// that is not unscoped; "any.<key>" for an unscoped key.
export const STORED_FIELDS = Object.freeze(new Set((() => {
  const out = ["event"];
  for (const s of Object.values(SCHEMAS)) {
    if (!s.event_props) {
      out.push(...Object.keys(s.enums), ...s.ints, ...s.bools, ...s.via_keys, ...Object.keys(s.strings));
      continue;
    }
    for (const k of s.unscoped) out.push(`any.${k}`);
    for (const [event, keys] of Object.entries(s.event_props)) {
      for (const k of keys) if (!s.unscoped.includes(k)) out.push(`${event}.${k}`);
    }
  }
  return out;
})()));

// The GET /api/e text: each accepted schema with its digest, the v4 last day and the version list.
export function banner() {
  const accepts = Object.keys(SCHEMAS).map((n) => `${n} (sha256:${digest(n)})`).join(", ");
  return `frontier-orchestration telemetry collector. POST only. Accepts schema ${accepts}. ` +
    `Schema 4 until ${V4_LAST_DAY}. fo_version list: ${VERSIONS.join(", ")}. See PRIVACY.md.\n`;
}
