-- CL-131 (A): what executes agent actions on a machine, as the host's doctor reports it (docs/host-report.schema.json, `executors`):
-- {"ordinary": bool|null, "create": bool|null, "launcher": bool|null} (null: the lookup itself failed). NULL here = a report that did not
-- carry it (an older doctor): the server says "unknown", never "no". Advisory only: nothing is refused because of it. Add-only (one column).

ALTER TABLE host_reports ADD COLUMN executors TEXT CHECK (executors IS NULL OR json_valid(executors));
