-- frontier-orchestration telemetry: aggregate counters only. No event rows, no ids, no IP, no
-- headers. Events cannot be linked to each other: there is no install id.
CREATE TABLE IF NOT EXISTS fo_budget (
  hour   text PRIMARY KEY,           -- 'YYYY-MM-DDTHH' (UTC): global count of admitted events
  n      integer NOT NULL            -- kept about 2 days, then deleted by api/prune.js
);
-- "day" is the start of the row's period. A bare field ('event', and every schema 4 field) has
-- one row per UTC day. A dotted field (schema 5: '<event>.<key>' or 'any.<key>') has one row per
-- UTC ISO week, and "day" is the Monday of that week.
CREATE TABLE IF NOT EXISTS fo_counts (
  day    date    NOT NULL,           -- period start: the UTC day, or the Monday of the UTC ISO week
  field  text    NOT NULL,           -- 'event', an allowlisted property name, or a dotted name
  value  text    NOT NULL,           -- an allowlisted value
  n      integer NOT NULL,
  PRIMARY KEY (day, field, value)    -- deleted by api/prune.js: a day row at 365 days, a week row
                                     -- when its last day (Monday + 6) is 365 days old
);
DROP TABLE IF EXISTS fo_installs;
