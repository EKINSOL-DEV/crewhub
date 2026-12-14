-- CL-530 part 2 (Sol r1). Add-only: ONE ADD COLUMN. What the OWNER approved when a wizard click made a lead-start request, as one JSON object:
-- the project's id, the computer that holds its folder, and the lane's execution values (session, model, effort, cwd, account, where). NULL = a request
-- that carries no approval of its own (the Team page's Start of an existing lead, a desktop wizard click): those keep the live rules. Every step of a
-- request that has one (the claim, the host's read, the first key, the answer) compares it with the CURRENT rows and VOIDS the request on any difference.
ALTER TABLE lead_start_requests ADD COLUMN approved TEXT CHECK (approved IS NULL OR json_valid(approved));
