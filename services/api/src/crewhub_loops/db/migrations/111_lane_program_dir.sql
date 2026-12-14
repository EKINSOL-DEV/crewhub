-- CL-744 (1 of 4). Add-only: ONE ADD COLUMN. The program's own folder of a lane: for a codex lane its codex home (the pane is told CODEX_HOME=<dir>), and
-- later (CL-770) for an opencode lane its config folder. NULL = none saved: the start does as before (nothing exported, nothing unset). A claude lane never
-- has one (it keeps `desired_account`): the CHECK names the lane's kind, so neither a new row nor a later change of the kind can hold both. The folder has
-- the shape of `claude_accounts.config_dir`: absolute, plain characters only, no `//`, no `..`, no trailing `/`. Every existing row reads NULL.
ALTER TABLE agent_lanes ADD COLUMN desired_program_dir TEXT
    CHECK (desired_program_dir IS NULL OR (kind <> 'claude'
           AND length(desired_program_dir) BETWEEN 2 AND 255
           AND desired_program_dir GLOB '/*'
           AND desired_program_dir NOT GLOB '*[^A-Za-z0-9._/-]*'
           AND desired_program_dir NOT GLOB '*/'
           AND desired_program_dir NOT GLOB '*//*'
           AND instr(desired_program_dir, '..') = 0));
