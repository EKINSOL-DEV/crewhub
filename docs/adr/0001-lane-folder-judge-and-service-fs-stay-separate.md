# ADR 0001: the lead start's folder rule and the service install's file toolkit stay apart from `hostpath.py`

Status: accepted, 15 November 2026 (the owner's answers to questions 2 and 3 of CL-592.6). Context: CL-592.6 made `clients/hostpath.py` the one owner of the host-file code that the host scripts share (the folder judge and its parser, the approved roots, the reader of a private file).

## 1. `crewhub_lane.check_folder` is a different rule, not a copy of the folder judge

`hostpath.judge_folder` answers a REPORT: for a folder the server asked about it answers one of six words (`outside_roots`, `missing`, `symlink`, `not_directory`, `unreadable`, `not_owned`) or nothing, decided against the approved roots (the home, or `host.toml`'s list), by a walk from `/` where every part is judged by the route rule (owner, mode, a link).

`clients/crewhub_lane.py` `check_folder` judges a lead's folder BEFORE a lead is started there: absolute, normalised, printable, **strictly under** this user's home (the home itself is refused), `lstat` of each part below the home, no link, and it **raises** `LaneError(..., "no_lane")` with fixed sentences (`missing_folder_sentence`, CL-530). `allow_missing` lets the start road accept the one project root folder the server vouches for, which is made later.

Folding the two would change either the words a report carries or the sentences the lead-start road shows a person, for no shared behaviour: one answers "what is wrong with this folder" in six words, the other refuses a start in a sentence. They stay two functions; a change to one is not a change to the other. If a rule of the route walk (owners, modes) must ever apply to the lead start too, that is a decision of its own, with the lead-start proofs.

## 2. `clients/service_fs.py` stays apart (for now)

The service install, update, uninstall and purge (`service_cmd.py`, `service_remove.py`, `service_update.py`) use their own descriptor toolkit, `service_fs.py`: safe delete through directory file descriptors, a delete only of a file with the recorded sha256, the lock, the reads of uninstall and purge (CL-536, CL-548). It has its own proofs. It does not use `hostpath.py`'s primitives, and `hostpath.py` does not use it.

Adopting `hostpath`'s primitives there is a ticket of its own, **after "purge my data" (CL-568) is built**: CL-568 builds on the delete road of CL-548, and moving its helpers first would change what that ticket proves.

## Consequences

- Two folder rules and two descriptor toolkits exist on purpose. A reader who finds them next to `hostpath.py` should come here before folding them.
- `crewhub.py` and `crewhub_host.py` share `hostpath.py` for the folder judge, the list parser, the approved roots and the private-file reader (see `docs/host-watch.md`, "Where the host-file code lives").
