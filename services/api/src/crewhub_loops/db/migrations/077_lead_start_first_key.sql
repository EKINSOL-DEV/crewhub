-- CL-421: the first key of a lead the owner's wizard click made. Two nullable columns on lead_start_requests, set by NOTHING but the wizard's own
-- request (lead_starts.open_request(first_key=True), in the same transaction that creates the lead): `first_key_until` is the end of the ten minutes in
-- which the host that claimed the request may register the digest of that lead's FIRST key (one route, one use), `first_key_used_at` is that use.
-- Every other request has NULL in both: no door. Create-only: no existing row is touched.
ALTER TABLE lead_start_requests ADD COLUMN first_key_until TEXT;
ALTER TABLE lead_start_requests ADD COLUMN first_key_used_at TEXT;
