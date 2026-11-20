// GET /api/stats?days=30 : aggregate counts for the maintainer (Bearer STATS_TOKEN).
// Also "series" (events per day, for the dashboard chart), "fields" (the field names present)
// and "budget" (admitted events per UTC hour for the last 48 hours, against the hourly limit).
// Two grains live in fo_counts (see e.js). Bare fields (schema 4 rows and the schema 5 "event"
// row) have one row per UTC day: they are summed over the day window, into "counts". Dotted
// fields ("<event>.<key>" and "any.<key>", schema 5) have one row per UTC ISO week, on its Monday:
// they are summed over whole weeks from "weeks_from" (the Monday of the first day of the window),
// into "by_event". So a by_event count can cover up to 6 days more than the day window. prune.js
// keeps a week row until the last day of its week is past the retention, so every week from
// "weeks_from" is still there, also for the longest window.
// Optional ?field=<name>: the per-period counts of one stored field, as "field_series", with
// "period" = "day" (bare) or "week" (dotted). Only names that can be stored are accepted.
import { db } from "./_db.js";
import { authorized, RETENTION_DAYS } from "./prune.js";
import { exactPath } from "./_path.js";
import { BUDGET_PER_HOUR } from "./_budget.js";
import { STORED_FIELDS, weekStart } from "./_schema.js";

// The answer holds private aggregates: no browser or proxy may keep a copy, not even of a 401.
const NO_STORE = { "cache-control": "no-store" };

const isDotted = (field) => field.includes(".");

export async function GET(request) {
  if (!exactPath(request, "/api/stats")) return new Response(null, { status: 404, headers: NO_STORE });
  if (!authorized(request, process.env.STATS_TOKEN)) return new Response(null, { status: 401, headers: NO_STORE });
  const params = new URL(request.url).searchParams;
  // At most RETENTION_DAYS: prune.js keeps every week that such a window reaches (see there).
  const days = Math.min(Math.max(parseInt(params.get("days") || "30", 10) || 30, 1), RETENTION_DAYS);
  // A field name that can never be stored is refused before any database call.
  const field = params.has("field") ? params.get("field") : null;
  if (field !== null && !STORED_FIELDS.has(field)) return new Response(null, { status: 400, headers: NO_STORE });
  // The first UTC day of the window is today - days + 1; whole weeks start on its Monday.
  const weeksFrom = weekStart(new Date(Date.now() - (days - 1) * 86400000));
  let rows, perDay, perHour, perField = [];
  try {
    const sql = db();
    const queries = [
      sql`SELECT field, value, sum(n)::int AS n FROM fo_counts
        WHERE (strpos(field, '.') = 0 AND day > (now() AT TIME ZONE 'utc')::date - ${days}::int)
           OR (strpos(field, '.') > 0 AND day >= ${weeksFrom}::date)
        GROUP BY field, value ORDER BY field, n DESC`,
      // to_char: the driver would turn a date column into a JS Date in the server's time zone.
      sql`SELECT to_char(day, 'YYYY-MM-DD') AS day, value, sum(n)::int AS n FROM fo_counts
        WHERE field = 'event' AND day > (now() AT TIME ZONE 'utc')::date - ${days}::int
        GROUP BY day, value ORDER BY day, value`,
      // This UTC hour and the 47 before it. prune.js deletes budget rows after 2 days.
      sql`SELECT hour, n FROM fo_budget
        WHERE hour >= to_char((now() AT TIME ZONE 'utc') - interval '47 hours', 'YYYY-MM-DD"T"HH24')
        ORDER BY hour`,
    ];
    if (field !== null) {
      queries.push(isDotted(field)
        ? sql`SELECT to_char(day, 'YYYY-MM-DD') AS period, value, sum(n)::int AS n FROM fo_counts
            WHERE field = ${field} AND day >= ${weeksFrom}::date
            GROUP BY day, value ORDER BY day, value`
        : sql`SELECT to_char(day, 'YYYY-MM-DD') AS period, value, sum(n)::int AS n FROM fo_counts
            WHERE field = ${field} AND day > (now() AT TIME ZONE 'utc')::date - ${days}::int
            GROUP BY day, value ORDER BY day, value`);
    }
    [rows, perDay, perHour, perField = []] = await Promise.all(queries);
  } catch {
    return new Response(null, { status: 503, headers: NO_STORE });
  }
  const counts = Object.create(null);
  const byEvent = Object.create(null);
  for (const r of rows) {
    const dot = r.field.indexOf(".");
    if (dot < 0) { (counts[r.field] ??= Object.create(null))[r.value] = r.n; continue; }
    // Split at the first dot: "<event>" or "any", then the key.
    const group = (byEvent[r.field.slice(0, dot)] ??= Object.create(null));
    (group[r.field.slice(dot + 1)] ??= Object.create(null))[r.value] = r.n;
  }
  const series = [];
  for (const r of perDay) {
    if (series.at(-1)?.day !== r.day) series.push({ day: r.day, counts: Object.create(null) });
    series.at(-1).counts[r.value] = r.n;
  }
  const budget = { per_hour: BUDGET_PER_HOUR,
    hours: perHour.map((r) => ({ hour: r.hour, n: r.n, saturated: r.n >= BUDGET_PER_HOUR })) };
  const body = { days, events: Object.values(counts.event || {}).reduce((a, b) => a + b, 0), counts,
    series, fields: Object.keys(counts), budget, by_event: byEvent, weeks_from: weeksFrom };
  if (field !== null) {
    const fieldSeries = [];
    for (const r of perField) {
      if (!fieldSeries.length || fieldSeries.at(-1).period !== r.period) fieldSeries.push({ period: r.period, counts: Object.create(null) });
      fieldSeries.at(-1).counts[r.value] = r.n;
    }
    body.field_series = fieldSeries;
    body.period = isDotted(field) ? "week" : "day";
  }
  return Response.json(body, { headers: NO_STORE });
}
