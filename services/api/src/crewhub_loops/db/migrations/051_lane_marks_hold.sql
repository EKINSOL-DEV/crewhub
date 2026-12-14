-- CL-173: a lead's own input to a lane (`crewhub lane prompt`, or a forwarded delivery of the lead) holds the lane's quiet wake for a while
-- (a `quiet` mark with `hold` = 1). Unlike a quiet mark set by `crewhub lane quiet` (hold = 0: it decides the episode for good), a hold only
-- delays the decision: a quiet that outlives it wakes. One column, no table rebuild.
ALTER TABLE lane_marks ADD COLUMN hold INTEGER NOT NULL DEFAULT 0 CHECK (hold IN (0, 1));
