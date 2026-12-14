-- CL-128: Ready for deploy and the Deploy request. A deploy is a REQUEST the owner makes and the operator agent executes on the machine;
-- the server never touches the host. The request records the exact sha of the repo's branch at the moment of the press (the operator
-- deploys that sha or refuses), the tickets that go out (a snapshot), and the operator's report. One open request per project (the
-- unique index), so a second press waits. A cancel of a RUNNING deploy goes to `cancelling` and keeps the slot until the operator reports
-- that it stopped, or the owner force-releases it (a typed confirmation, only after the operator went silent past its lease, audited):
-- an expired lease alone never frees the slot, because silence proves nothing about the process. Add-only: two tables and one index.
CREATE TABLE deploys (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(id),
    state         TEXT NOT NULL CHECK (state IN ('requested', 'running', 'cancelling', 'done', 'failed', 'refused', 'cancelled')),
    repo          TEXT NOT NULL CHECK (length(repo) BETWEEN 3 AND 140),
    branch        TEXT NOT NULL CHECK (length(branch) BETWEEN 1 AND 100),
    sha           TEXT NOT NULL CHECK (length(sha) = 40 AND sha NOT GLOB '*[^0-9a-f]*'),
    requested_by  TEXT NOT NULL REFERENCES principals(id),
    requested_at  TEXT NOT NULL,
    claimed_by    TEXT REFERENCES principals(id),
    claimed_at    TEXT,
    lease_expires_at TEXT,
    finished_at   TEXT,
    outcome       TEXT CHECK (outcome IS NULL OR outcome IN ('check_ok', 'check_red', 'drain', 'deploy_failed', 'smoke_failed', 'sha_mismatch', 'deploy_in_progress_on_host', 'cancelled', 'released', 'other')),
    report        TEXT NOT NULL DEFAULT '' CHECK (length(report) <= 80),
    failing_json  TEXT NOT NULL DEFAULT '[]' CHECK (length(failing_json) <= 8000),
    passed_count  INTEGER CHECK (passed_count IS NULL OR passed_count >= 0),
    failed_count  INTEGER CHECK (failed_count IS NULL OR failed_count >= 0),
    moved_count   INTEGER CHECK (moved_count IS NULL OR moved_count >= 0),
    skipped_count INTEGER CHECK (skipped_count IS NULL OR skipped_count >= 0),
    revision      INTEGER NOT NULL DEFAULT 1,
    CHECK ((state IN ('done', 'failed', 'refused', 'cancelled')) = (finished_at IS NOT NULL)),
    CHECK (state <> 'requested' OR claimed_by IS NULL),
    CHECK (state NOT IN ('running', 'cancelling') OR claimed_by IS NOT NULL)
);
CREATE UNIQUE INDEX uq_deploys_one_open ON deploys(project_id) WHERE state IN ('requested', 'running', 'cancelling');
CREATE INDEX idx_deploys_project ON deploys(project_id, requested_at);

-- What the press covered: the tickets in the Ready for deploy column at that moment (key and title as they were).
CREATE TABLE deploy_tickets (
    deploy_id TEXT NOT NULL REFERENCES deploys(id),
    ticket_id TEXT NOT NULL REFERENCES tickets(id),
    key       TEXT NOT NULL,
    title     TEXT NOT NULL,
    position  INTEGER NOT NULL,
    PRIMARY KEY (deploy_id, ticket_id)
);
