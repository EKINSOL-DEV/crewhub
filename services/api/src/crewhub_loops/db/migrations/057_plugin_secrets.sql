-- CL-259 step 3: the values of the secrets a plugin declares (`secrets` in its plugin.json), per INSTALLATION.
-- Only ciphertext lives here: AES-256-GCM, a fresh random 12-byte nonce per write, the associated data
-- `plugin-secrets/v1/<plugin>/<name>` (a row cannot be moved to another plugin or name). The key is a file the
-- operator places, never in the database. Every plaintext is a 2-byte length, the value (at most 4096 bytes) and zero
-- bytes up to 4098 bytes, so every ciphertext is the same 4114 bytes (the length does not show the value's length). A removed secret is a deleted row, never an empty ciphertext.
CREATE TABLE plugin_secrets (
    plugin_id  TEXT NOT NULL CHECK (length(plugin_id) BETWEEN 2 AND 24
                                    AND plugin_id NOT GLOB '*[^a-z0-9-]*'),
    name       TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 40 AND name NOT GLOB '*[^a-z0-9_-]*'),
    nonce      BLOB NOT NULL CHECK (length(nonce) = 12),
    ciphertext BLOB NOT NULL CHECK (length(ciphertext) = 4114),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL REFERENCES principals(id),
    PRIMARY KEY (plugin_id, name)
) WITHOUT ROWID;
