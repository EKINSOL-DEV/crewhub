-- CL-21 R6a (EKI-274 answer 1): a person's Publish click is a publish request. It is open while
-- `publish_requested_at IS NOT NULL AND published_at IS NULL`; the lead's tag and publish calls are only
-- accepted then. Both columns are cleared when the person withdraws the request.
ALTER TABLE releases ADD COLUMN publish_requested_at TEXT;
ALTER TABLE releases ADD COLUMN publish_requested_by TEXT REFERENCES principals(id);
