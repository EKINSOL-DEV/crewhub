-- CL-330: what a check on the machine found for one claude account folder: whether the folder is there, whether the tool is signed in there, and a short FINGERPRINT of the organisation it is signed in
-- to (12 hex characters of a hash of the id the tool reports with `claude auth status --json`; never the id, a name, a token or an e-mail). The fingerprint is only there to say "these two folders are
-- the same organisation". One row per account (the latest check), written by whoever may read the account inventory (a human admin, or the crewhub lead's admin key: `crewhub accounts check`).
-- Create-only: no existing row is touched.
CREATE TABLE claude_account_checks (
    account_id INTEGER PRIMARY KEY REFERENCES claude_accounts(id),
    state      TEXT NOT NULL CHECK (state IN ('signed_in', 'signed_out', 'folder_missing', 'unknown')),
    org_key    TEXT CHECK (org_key IS NULL OR (length(org_key) = 12 AND org_key NOT GLOB '*[^0-9a-f]*')),
    checked_at TEXT NOT NULL,
    checked_by TEXT NOT NULL REFERENCES principals(id)
);
