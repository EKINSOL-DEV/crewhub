-- CL-583 / CL-584. Add-only: ONE nullable column on each of two tables. `image_id` is the id of the stored image of a project (its icon) or of an agent (instead of the letter): an `attachments` row in the
-- uploads store (a 128x128 PNG made by the decode worker, bound at once so the janitor never takes it). NULL = no image: the web shows the letters as before. Written only by the owner's own session.
ALTER TABLE projects ADD COLUMN image_id TEXT REFERENCES attachments(id);
ALTER TABLE agents ADD COLUMN image_id TEXT REFERENCES attachments(id);
-- An attachments row that is a project's or an agent's picture says so (`purpose = 'entity-image'`; NULL = an ordinary attachment). The ticket, comment, chat and report binders and the attachment routes refuse such a row.
ALTER TABLE attachments ADD COLUMN purpose TEXT;
