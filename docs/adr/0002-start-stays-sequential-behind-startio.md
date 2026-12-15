# ADR 0002: the start road stays one sequential body, behind three small types (`StartSpec`, `StartIO`, `StartResult`)

Status: accepted, 15 November 2026 (the owner's three answers on CL-592.7: "Input, effects and result behind three small types; the body stays", "Inside crewhub.py; candidate 10 moves it to a sibling later", "This refactor first; CL-557 then changes one place"). Built in six steps, each proven to change no behaviour: A #1143, B1 #1567, B2 #1571, C #1572, D #1574, E #1577, F this one.

## Context

Four roads start a program in a herdr pane: `crewhub agent start`, `crewhub setup` (and its restart of a stopped lead), `crewhub lead start`/`lead new`, and the lane runner (`crewhub lane start`, the host watch's lead-start). Fixes had come per road (CL-570, 556, 544, 530, each "road X forgot check Y"). The roads already converged on ONE function, `agent_start` -> `_agent_start` (about 350 lines: the checks, the key, the pane, the lane row, the folder, the typed chain, the program, the trust step, the proof). What was not one shape was its **input** (an `argparse` namespace with about twenty optional attributes, read by `getattr`), its **effects** (inline calls of module functions that the tests patch by name) and its **output** (a tuple, a raised `Answer`, and two side channels: `args.started_pane` and the `_pane`/`_result` keys of `extras`).

## Decision

1. **Input: `StartSpec`**, a frozen dataclass: everything a start is told. A road builds one directly (`start_lead`, `_start_spec` for `lead new` and `setup`, setup's restart); the argparse namespace of `crewhub agent start` and the tests' namespaces are turned into one by `StartSpec.from_namespace`, the one place that knows the old attribute names and their defaults. `_agent_start(spec, io)` reads nothing from a namespace.
2. **Effects: `StartIO`**, a protocol with one verb per effect (51 of them). Most verbs are named like the function they call; some are not, for example `look_command`, `in_folder`, `login_admin`, `admin_api`, `dialog_showing`, `new_nonce`, `listed_models` and `program_refusal`. `RealStartIO` calls each of its module functions BY NAME at the moment of the call and never binds one at import: the tests patch module names (`cli.herdr_agents`, ...) and keep working unchanged. A verb is the call it replaces: the same arguments (a call made with two arguments is not made with three), the same moment.
3. **Result: `StartResult`**, made by the road that wants it and passed in (`start_lead(..., result=...)`; the spec's `start_result`): `pane` is the pane THIS start made, set the moment it exists and known through EVERY exit (a failure, an `Answer`, any other raise, a deadline: the notice guard needs it, CL-556); `word`, `detail`, `facts` are the whole outcome that `start_lead` sets at its end. A road that passes none gets nothing; `agent_start` still returns its tuple and a start still raises `Answer` as before.
4. **The refusals are plain functions** (`refuse_usage`, `refuse_effort`, `refuse_session`, `refuse_config_dir`, `refuse_bare_folder`, `lead_key_answer`, `doctor_answer`, `api_trust_answer`): values in, the sentence or the answer out, **called at the same points** of the body where the `if` stood. They are not gathered into one function that runs first: the refusals are interleaved with effects (the models file, the login, the admin name, the herdr checks), and reading those early would change the order in which the start touches the machine. A decision that needs a read only sometimes takes that read as a callable and asks it under the same condition and at the same moment as before. `services/api/tests/test_start_checks.py` pins them with plain values (the sentences written out, and "asked only when needed" with counters).
5. **The body stays sequential.** The card behind this ticket asked for a pure `plan_start` that yields every step and its refusal words. We did not do that (below).

## Why there is no pure planner

The steps after the pane exists depend on live answers at each step (herdr's agent list, the pane's screen, a trust dialog, a refusal text) and on waits with deadlines. Turning them into a yielded plan would be a rewrite of security-reviewed code (the key is made here, the trust dialog is answered here, every herdr call's argv is a contract with the pane), not a change of shape, and the ticket forbade any behaviour change. The pure part that exists is the layer of pre-check refusals (point 4); the effect layer has ONE seam (point 2), so a fix such as CL-556's is written once and tested with fakes by design. If the seam ever proves too coarse a planner can be built on the same three types.

## What stays outside `io`, on purpose

- **The process environment is a hidden input.** The start reads `CREWHUB_HERDR_SESSION`, `CLAUDE_CONFIG_DIR` and `CREWHUB_SECRETS_DIR` from `os.environ` in its body, and `pane_exports` (otherwise a plain helper) reads one more, `CREWHUB_LOOPBACK_PORT`, and `LaneRealIO.start` sets four variables (`CREWHUB_SECRETS_DIR`, `CREWHUB_SOCKET`, `CREWHUB_PROGRAM_DIRS`, `CLAUDE_CONFIG_DIR`) for the duration of a lane start and puts them back. It works; it is the one input that is not in the spec. Moving it is a later step of its own (an `io.environ()` verb, or spec fields), because it changes what the host watch does, and this row promised none.
- **The two context variables of the deadline** (`_START_DEADLINE`, `_START_HARD`) are module state set around the whole start (CL-287, CL-538).
- **The module state of the host watch's program judgement** (`HOST_WATCH_RULE`, `PROGRAM_REFUSED`, `PROGRAM_FOLDER`, CL-723): the host watch owns it. `io.check_program`, `io.program_refusal` and `io.agent_path_prefix` read it where the start read it, and the sentence is read AFTER the login look, because each judgement of the program rewrites it.
- **Two verbs are behind `io`, but what the real ones call inside still reads herdr by the module's own names**: the body asks `io.not_ready_sentence` and `io.start_refusal_is_name`, and `RealStartIO` forwards them to `not_ready_sentence` (through `waiting_question_line`, a screen read) and `start_refusal_is_name` (through `herdr_agents`). A fake `io` that replaces these two verbs is cut off from herdr; a fake that keeps `RealStartIO`'s forwards for them still reaches the real functions. They are forwards for now.
- **The pure helpers** (the proof's readers, `first_message`, `start_arguments`, `typed_word`) stay plain functions. `pane_exports` is one too, except for the one environment variable named above.

## Checking changes to startup

Use a recording `StartIO` to compare the same start before and after a change. Cover each entry point, program, pane placement and failure, including timeouts and trust prompts. Compare the result, the commands sent to herdr, stderr, the pane and the order of effects. A fake cannot verify what happens in a live terminal.

See `services/api/tests/test_start_checks.py` for refusal cases and `services/api/tests/test_half_start.py` for the lane runner contract.

## Consequences

- A new effect of a start is a new verb of `StartIO` (and its one-line forward in `RealStartIO`); a new input is a field of `StartSpec`; a new refusal that is a decision of plain values is a function like the eight above, called at the point where it is decided.
- CL-557's herdr changes (`agent prompt --wait`, `--env` on the create, `pane wait-output`) now change `RealStartIO` and the body's call sites once, not four roads.
- The unknown-key rule: the lane runner's extras are applied with `dataclasses.replace(spec, **extras)`, so a key that is not a field of `StartSpec` is a `TypeError` that reaches the runner's `except Exception` (answer `start_unproven`, "the start stopped on an error (TypeError)", before any pane exists). One test, `test_contract_the_servers_real_lane_and_request_reach_the_runner_unchanged_and_the_id_is_the_marker` in `test_half_start.py`, pins that every key `LaneRealIO.start` puts there is a field.
- CL-592.9 moves `StartSpec`, `StartIO`, `RealStartIO`, `StartResult` and the start body to a sibling file through the loader of candidate 3, with the trusted-member lists; until then they live inside `clients/crewhub.py` (a new trusted file is an install-story change, which is that ticket's own question).

## Words

- **road**: one of the four ways a start begins (`agent start`, `lead new`/`setup`, `lead start`/the host watch, the lane runner); all of them end in `agent_start`.
- **StartSpec**: everything one start is told, frozen; the only input of `_agent_start`.
- **StartIO**: the effects of a start, one verb each; `RealStartIO` is the real one (module functions by name at call time).
- **StartResult**: what a start leaves behind for the road that asked: the pane it made (through every exit) and the whole outcome.
