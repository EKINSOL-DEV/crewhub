-- CL-546: the links on a project's Overview (a label and an http(s) address each). Add-only: one CREATE TABLE. The rules (12 a project, the label and
-- address shapes) are the domain's; the CHECKs below are the last net. Archived projects keep their links (read only: the domain refuses a write).
CREATE TABLE project_links (
    id         TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    label      TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 60),
    url        TEXT NOT NULL CHECK (length(url) <= 2000 AND (url GLOB 'http://?*' OR url GLOB 'https://?*')),
    position   INTEGER NOT NULL CHECK (position >= 1),
    created_by TEXT NOT NULL REFERENCES principals(id),
    created_at TEXT NOT NULL
);
CREATE INDEX idx_project_links_project ON project_links(project_id, position);
