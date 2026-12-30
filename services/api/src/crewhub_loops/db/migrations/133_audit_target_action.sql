-- CL-853: ADD-ONLY, one index. Who could work in a project at an earlier moment is read from the audit lines of ONE account, for one kind of change and
-- after one moment (`domain/stood_then.py`). By `idx_audit_entries_target` (target_id, id) that reads every line of the account; by this one only the
-- lines of that kind after that moment. The old index stays: other questions ask for the newest lines of an account of any kind. No line changes.
CREATE INDEX idx_audit_entries_target_action ON audit_entries (target_id, action, ts);
