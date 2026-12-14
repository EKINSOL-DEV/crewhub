-- CL-26 T50 (P4): the herdr session a delivery was last claimed for (`attempted_session`), set at claim. The
-- recipient revalidation (claim and /started) settles an ineligible delivery without sending; this says where an
-- attempt was aimed. Existing rows (incl. the 006 `planned` ones) keep NULL.
ALTER TABLE deliveries ADD COLUMN attempted_session TEXT;
