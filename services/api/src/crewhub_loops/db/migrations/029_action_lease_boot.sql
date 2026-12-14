-- AG7b: the attempt lease is fenced on the boot clock, never on wall time. The API and the executor run on
-- the same kernel, so CLOCK_BOOTTIME (suspend-aware, immune to wall-clock jumps and corrections) is one
-- clock for both; the boot id says which boot the seconds belong to (a different boot id = expired).
-- `lease_until` stays as the wall-time display of the same lease.

-- DRAIN PRECONDITION. A controller from before this migration (AG7a) talks to herdr directly and holds no
-- boot-clock lease: nothing on the server can fence it, revoke its token or prove it is gone. So this
-- migration never meets one: if any action is unfinished with a claimed attempt, it ABORTS, changes nothing
-- (the runner rolls the transaction back and leaves user_version alone) and says why. Stop, let the action
-- finish or end it, confirm no `crewhub_agentctl` process runs, retry.
CREATE TEMP TABLE ag7b_drain (in_flight INTEGER NOT NULL);
CREATE TEMP TRIGGER ag7b_drain_check BEFORE INSERT ON ag7b_drain WHEN NEW.in_flight > 0
BEGIN
    SELECT RAISE(ABORT, 'agent actions in flight: drain them before deploying');
END;
INSERT INTO ag7b_drain
SELECT count(*) FROM agent_actions WHERE finished_at IS NULL AND (attempt >= 1 OR attempt_id IS NOT NULL);
DROP TABLE ag7b_drain;

ALTER TABLE agent_actions ADD COLUMN lease_boot_expires REAL;
ALTER TABLE agent_actions ADD COLUMN lease_boot_id TEXT
    CHECK (lease_boot_id IS NULL OR length(lease_boot_id) BETWEEN 1 AND 40);
