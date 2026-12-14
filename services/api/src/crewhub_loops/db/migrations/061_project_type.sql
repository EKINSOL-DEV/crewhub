-- CL-294: a project may have a type (development, marketing, personal ...): an id of config/project-types.json. NULL = a project
-- as it was before types: no template, no extra skills, everything works as today. No CHECK on the list: the file is the list,
-- so a release that reads a project with a newer type id does not break (the API validates a type on write).
ALTER TABLE projects ADD COLUMN type TEXT CHECK (type IS NULL OR (length(type) BETWEEN 1 AND 32
                                                  AND type NOT GLOB '*[^a-z0-9-]*' AND type GLOB '[a-z]*'));
