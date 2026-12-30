-- Only a rolled-back report for an eligible publication can create a retry.
-- Existing releases stay unmarked. The UTC date and ordered members are already
-- frozen in published_at and release_tickets. A person may edit the version or
-- title later, so keep the original redacted display label while work is pending.
ALTER TABLE releases ADD COLUMN report_retry_label TEXT CHECK (length(report_retry_label) <= 80);
ALTER TABLE releases ADD COLUMN report_retry_step INTEGER CHECK (
    report_retry_step IS NULL OR (typeof(report_retry_step) = 'integer' AND report_retry_step BETWEEN 0 AND 6)
);
ALTER TABLE releases ADD COLUMN report_retry_at TEXT;
CREATE INDEX idx_releases_report_due ON releases(report_retry_at, id) WHERE report_retry_at IS NOT NULL;
