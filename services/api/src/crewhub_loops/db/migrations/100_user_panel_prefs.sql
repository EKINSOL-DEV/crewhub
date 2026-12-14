-- Folded cards of the ticket page's side column (CL-525), per person. A row says whether a card is folded; no row = open.
CREATE TABLE user_panel_prefs (
    user_id TEXT NOT NULL REFERENCES users(principal_id) ON DELETE CASCADE,
    panel   TEXT NOT NULL,
    folded  INTEGER NOT NULL CHECK (folded IN (0, 1)),
    PRIMARY KEY (user_id, panel)
);
