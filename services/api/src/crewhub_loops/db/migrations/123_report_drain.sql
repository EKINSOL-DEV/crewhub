-- A stop can commit too late. Only a separate, positive acknowledgement of
-- an already stopped report boot can confirm the number of admitted samples.
-- Existing boots have no proof of a timely stop and remain unconfirmed.
ALTER TABLE builtin_shadow_boots ADD COLUMN report_confirmed_count INTEGER
    CHECK (report_confirmed_count IS NULL OR
           (typeof(report_confirmed_count) = 'integer' AND report_confirmed_count >= 0));

CREATE TRIGGER builtin_shadow_boots_no_initial_confirmation BEFORE INSERT ON builtin_shadow_boots
WHEN NEW.report_confirmed_count IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'a report drain cannot be confirmed at startup');
END;

CREATE TRIGGER builtin_shadow_boots_confirm_once BEFORE UPDATE ON builtin_shadow_boots
WHEN NEW.report_confirmed_count IS NOT OLD.report_confirmed_count AND
     (OLD.feature_id <> 'release-report' OR OLD.stopped_at IS NULL OR OLD.report_confirmed_count IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'only a stopped report boot can be confirmed once');
END;
