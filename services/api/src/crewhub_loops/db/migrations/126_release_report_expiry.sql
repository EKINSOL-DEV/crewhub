-- Expiration is durable across restarts, without replacing the original retry facts.
ALTER TABLE releases ADD COLUMN report_retry_expired_at TEXT;
-- The list uses publication time for historical recovery. Quotas use actual write time.
ALTER TABLE reports ADD COLUMN recovered_at TEXT;
CREATE INDEX idx_reports_chronological ON reports(created_at);
