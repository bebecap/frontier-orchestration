// GET /api/prune : daily cron. Deletes the counters that are past the retention, and hourly budget
// rows older than 2 days.
// A bare field (schema 4 and the "event" row) has one row per UTC day: it is deleted when its day
// is RETENTION_DAYS old. A dotted field (schema 5) has one row per UTC ISO week, dated at its
// Monday: it is deleted only when the last day of its week (Monday + 6) is RETENTION_DAYS old, so
// when the Monday is WEEK_RETENTION_DAYS old. stats.js caps its window at RETENTION_DAYS, so its
// first week (the Monday of today - RETENTION_DAYS + 1) is never a deleted week.
import { db } from "./_db.js";
import { timingSafeEqual } from "node:crypto";
import { exactPath } from "./_path.js";

export const RETENTION_DAYS = 365;
export const WEEK_RETENTION_DAYS = RETENTION_DAYS + 6;

export function authorized(request, secret) {
  const got = Buffer.from(request.headers.get("authorization") || "");
  const want = Buffer.from(`Bearer ${secret || ""}`);
  return Boolean(secret) && got.length === want.length && timingSafeEqual(got, want);
}

export async function GET(request) {
  if (!exactPath(request, "/api/prune")) return new Response(null, { status: 404 });
  if (!authorized(request, process.env.CRON_SECRET)) return new Response(null, { status: 401 });
  const sql = db();
  await sql`DELETE FROM fo_counts
    WHERE (strpos(field, '.') = 0 AND day <= (now() AT TIME ZONE 'utc')::date - ${RETENTION_DAYS}::int)
       OR (strpos(field, '.') > 0 AND day <= (now() AT TIME ZONE 'utc')::date - ${WEEK_RETENTION_DAYS}::int)`;
  await sql`DELETE FROM fo_budget WHERE hour < to_char((now() AT TIME ZONE 'utc') - interval '2 days', 'YYYY-MM-DD"T"HH24')`;
  return Response.json({ ok: true });
}
