-- CL-496 S1: the saved layout of the Automations graph, one row per project (note docs/notes/cl496-automations-graph.md §6).
-- This migration adds one table and leaves existing tables and rows unchanged.
-- `layout` is JSON `{"v": 1, "nodes": {"<node id>": {"x": int, "y": int}}}`; the size cap (32 KB) is a CHECK here and
-- checked again, with the node and coordinate limits, in `domain/automation_layout.py`. `revision` is the compare-and-swap
-- counter of PUT /api/projects/{slug}/automations/layout (no row = revision 0).
CREATE TABLE automation_layouts (
    project_id  TEXT PRIMARY KEY REFERENCES projects(id),
    layout      TEXT NOT NULL CHECK (json_valid(layout) AND length(layout) <= 32768),
    revision    INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    updated_at  TEXT NOT NULL,
    updated_by  TEXT NOT NULL REFERENCES principals(id)
) WITHOUT ROWID;
