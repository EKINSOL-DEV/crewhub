-- A g-man notification is claimed (CAS) before the CLI prompts g-man, so two drains never both send.
-- A claim whose `/sent` never arrives is closed as `uncertain` by the sweep, never resent.
ALTER TABLE notifications ADD COLUMN claim_id TEXT;
ALTER TABLE notifications ADD COLUMN claimed_at TEXT;
