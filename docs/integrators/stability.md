# Stability

What an integrator can build on, what can move under it, and how changes are meant to reach you. This file
separates **what the code does today** (checked by `services/api/tests/test_integrator_stability.py`) from
**policy** (a commitment people make, which no test can check).

## What exists today

| Surface | Versioned how | Stable today? |
|---|---|---|
| Event envelope | `v: 1` on every event and every heartbeat, typed as the constant `1` in `contracts/events.py`. | The field set of the envelope. A change of meaning or removal needs `v: 2`; nothing emits it today. |
| Event types and payloads | Not versioned. `EVENT_TYPES` is the list the `types` filter accepts. | Existing type names and payload keys: yes by policy. New types and new payload keys: can appear at any time. |
| Team snapshot | `v: 1` (constant in `docs/team.schema.json`). | Yes. The `GET` answer adds the server-side keys `lead` and `unsentInput`. |
| REST paths | **Not versioned.** Every path starts with `/api/`, there is no `/v1`. | The paths in `read-model.md`: by policy. |
| REST responses | Not versioned. Field names are camelCase and come from the models in `contracts/`. | Existing fields: by policy. New fields can appear. |
| Error bodies | `{"error": {"code", "message", "detail"}}`. | The shape and the `code` strings your client branches on: by policy. `message` and `detail` are for people. |
| CLI output | `--json` is one line of JSON; plain text is not stable. | `--json` for the commands in `cli.md`: by policy, with the exceptions listed there. Exit codes 0, 1, 2, 3: by policy. Plain text: **no**. |
| Schema | `openapi_url=None`: no generated schema. | `read-model.md` and the test that compares it with the code are the contract. |

**Not available:** a changelog file, an API version in the path or in a header, a deprecation header such as
`Deprecation` or `Sunset`, a machine-readable list of event payload schemas, and an event type registry in code.
`README.md` lists these under "Proposed changes".

## Which changes break you

Treat these as breaking, and a client should fail loudly when it meets them:

- A different `v` on an envelope or a snapshot.
- A removed or renamed event type, payload key, response field, path, query parameter, error code or CLI flag.
- A changed meaning or type of an existing field (an id that stops being a string, a nullable that becomes
  required).
- A narrower set of values where your client matches on them (for example an enum value that is removed).

Treat these as **compatible**, and ignore what you do not know:

- New event types (an unknown `type` is skipped, never an error), new payload keys, new response fields, new
  optional query parameters, new endpoints, new enum values in fields that say "one of" in these docs, new CLI
  commands.
- New values of `reason`, `state`, `resolution` and similar enums in events. The catalogue lists today's values;
  a client must not crash on another one.
- Event types that are emitted but not accepted by `types=` (see `events.md`) becoming accepted.

## Policy: how breaking changes are announced

These rules are the intended practice. They are not enforced by code, and the ones that need a tool are listed in
"Proposed changes" in `README.md`.

1. A breaking change to anything in `docs/integrators/` is made in a pull request that changes the affected
   document and its drift test in the same commit. The tests in this repository (events, read model, states,
   access, CLI, team) fail the build when code and document disagree, so a change to the pinned parts cannot land silently. The prose of a document is not compared by a test.
2. The pull request title starts with `BREAKING:` and the description says what breaks and what to use instead.
   The lead merges it; integrators find it in the repository history of `docs/integrators/`.
3. **Deprecation rule.** A field, path, flag, event type or error code that integrators may rely on is first marked
   **Deprecated** in the document that lists it, with the replacement, and keeps working for at least one full
   release cycle of the crewhub-loops release train (releases are in `read-model.md`; there is no fixed calendar
   today) before it is removed. A removal without that step is a bug to be reverted.
4. An envelope or snapshot change that cannot be made compatibly gets a new `v`. The server then sends both
   versions for one cycle where it can, and the old one is documented as deprecated.
5. Additions never need an announcement beyond the document and its test.

Until policy point 3 has a date attached (a release number per deprecation), treat "one full release cycle" as
the minimum, not a promise of a specific time.

## Practical rules for a client

- Pin nothing to text output, to the order of keys, or to the `message` of an error.
- Branch on `type` and on error `code`, never on prose.
- Keep an allow-list of the event types you handle and skip the rest.
- Refetch the object an event names when you need more than the payload: payloads are small on purpose.
- Re-read `events.md` and `read-model.md` when their tests change: a failing drift test in this repository is the
  earliest sign that a contract moved.
