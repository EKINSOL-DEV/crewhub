-- CL-43 O5a: the onboarding wizard's state, one row per step (PLAN-onboarding §2.2, §4.1). Add-only: one new table and its seed
-- rows, no change to an existing table (safe in the migration runner's drain-checked BEGIN IMMEDIATE batch).
--
-- Seed: an EXISTING install is all `skipped`, by `system`: setup was closed by `system` (it had its users before setup existed) or is
-- still undecided (the legacy case, which the start-up hook closes by `system` too), so its admin is never offered an onboarding.
-- A fresh install (setup still open, or made by a person) starts all `pending`. `meta.onboarding_completed_at` (nothing pending) and
-- `meta.onboarding_dismissed_at` are written by the API only.
CREATE TABLE onboarding_steps (
    step       TEXT PRIMARY KEY CHECK (step IN ('tools', 'lead', 'tailscale', 'project', 'tutorial', 'inbox')),
    state      TEXT NOT NULL CHECK (state IN ('pending', 'done', 'skipped')),
    -- ids only, written by server code (O6c, O7, O8a), never by a request body
    data       TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(data) AND length(data) <= 2048),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);

INSERT INTO onboarding_steps (step, state, data, updated_at, updated_by)
SELECT s.step,
       CASE WHEN NOT EXISTS (SELECT 1 FROM meta WHERE key = 'setup_state' AND value = 'open')
                 AND NOT EXISTS (SELECT 1 FROM meta WHERE key = 'setup_completed_by' AND value <> 'system')
            THEN 'skipped' ELSE 'pending' END,
       '{}', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'system'
FROM (SELECT 'tools' AS step UNION ALL SELECT 'lead' UNION ALL SELECT 'tailscale'
      UNION ALL SELECT 'project' UNION ALL SELECT 'tutorial' UNION ALL SELECT 'inbox') AS s;

-- Nothing is pending on an existing install, so the wizard is finished by definition (the invariant the API keeps: completed when no
-- step is pending). The wizard is offered only while a step is pending.
INSERT OR IGNORE INTO meta (key, value, updated_at)
SELECT 'onboarding_completed_at', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE NOT EXISTS (SELECT 1 FROM onboarding_steps WHERE state = 'pending');
