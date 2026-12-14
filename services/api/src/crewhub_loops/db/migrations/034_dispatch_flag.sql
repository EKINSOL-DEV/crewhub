-- CL-43 O1a: the dispatch flag. Add-only (one INSERT, no table rebuild, no DDL): safe in the
-- migration runner's drain-checked BEGIN IMMEDIATE batch. Every database that migrates, existing
-- or fresh, gets '1' (routes as before); only a fresh generic bootstrap with CHL_DISPATCH_INITIAL=gated
-- writes '0' afterwards (seed/config_loader.py). A missing row also reads as open.
INSERT OR IGNORE INTO meta (key, value, updated_at) VALUES ('dispatch_enabled', '1', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
