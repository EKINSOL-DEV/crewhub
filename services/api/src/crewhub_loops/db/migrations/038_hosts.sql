-- CL-43 O3a: hosts, host keys and the host report (PLAN-crewhub-loops-onboarding §3.1, §4.1).
-- A host is not an agent: its key (`chh_…`) opens one route (the report of its own host), nothing else.
-- Add-only: four new tables and their indexes, no change to an existing table (safe in the migration
-- runner's drain-checked BEGIN IMMEDIATE batch).

CREATE TABLE hosts (
    id         TEXT PRIMARY KEY,
    label      TEXT NOT NULL UNIQUE CHECK (length(label) BETWEEN 1 AND 64),
    is_local   INTEGER NOT NULL DEFAULT 0 CHECK (is_local IN (0, 1)),
    disabled   INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1)),
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX uq_hosts_local ON hosts(is_local) WHERE is_local = 1;

CREATE TABLE host_keys (
    fingerprint  TEXT PRIMARY KEY,
    host_id      TEXT NOT NULL REFERENCES hosts(id),
    digest       TEXT NOT NULL UNIQUE,
    created_at   TEXT NOT NULL,
    revoked_at   TEXT,
    last_used_at TEXT
);
CREATE INDEX idx_host_keys_host ON host_keys(host_id);

-- The latest report only, replaced in one transaction. `*_installed` is tri-state: NULL means the
-- lookup itself failed (never "not installed").
CREATE TABLE host_reports (
    host_id            TEXT PRIMARY KEY REFERENCES hosts(id),
    v                  INTEGER NOT NULL,
    seq                INTEGER NOT NULL,
    os                 TEXT NOT NULL,
    arch               TEXT NOT NULL,
    doctor_version     TEXT NOT NULL,
    herdr_installed    INTEGER CHECK (herdr_installed IN (0, 1)),
    herdr_version      TEXT,
    herdr_sessions     TEXT NOT NULL,
    docker_installed   INTEGER CHECK (docker_installed IN (0, 1)),
    docker_version     TEXT,
    tailscale_installed INTEGER CHECK (tailscale_installed IN (0, 1)),
    tailscale_version  TEXT,
    tailscale_serving  INTEGER NOT NULL CHECK (tailscale_serving IN (0, 1)),
    observed_at        TEXT NOT NULL,
    received_at        TEXT NOT NULL,
    content_sha256     TEXT NOT NULL
);

CREATE TABLE host_tools (
    host_id      TEXT NOT NULL REFERENCES hosts(id),
    tool         TEXT NOT NULL,
    profile      TEXT NOT NULL,
    installed    INTEGER CHECK (installed IN (0, 1)),  -- NULL: the lookup itself failed
    version      TEXT,
    auth         TEXT,
    auth_method  TEXT,
    providers    TEXT NOT NULL,
    capabilities TEXT NOT NULL,
    error_code   TEXT,
    observed_at  TEXT NOT NULL,
    PRIMARY KEY (host_id, tool, profile)
);
