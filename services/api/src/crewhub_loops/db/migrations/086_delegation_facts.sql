-- CL-459 s3a (Sol round 1, P1): the owner approves a bound request only when the card shows what it is bound to. A delegation stored the HASH of its
-- body and nothing else, so a card could name the action and the target but not the rest of the body. `facts` holds the plain lines the card shows
-- (a JSON array of {name, value}), written once when the request is bound, and no statement ever updates it.
-- Add-only: one nullable column. Only the actions that need it fill it (remotes.add, remotes.remove), every other row stays NULL.
ALTER TABLE delegations ADD COLUMN facts TEXT CHECK (facts IS NULL OR (json_valid(facts) AND json_type(facts) = 'array'));
-- what the owner saw is what stays: once the request is made, no statement may change its facts (the same rule as the other bound columns)
CREATE TRIGGER trg_delegations_facts BEFORE UPDATE OF facts ON delegations
WHEN NEW.facts IS NOT OLD.facts
BEGIN
    SELECT RAISE(ABORT, 'delegation_bound');
END;
