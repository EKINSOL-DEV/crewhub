# Admin keys and delegated changes (AG6)

An admin key identifies the enabled crewhub lead. It does not authorize a privileged change by itself.
Send `Crewhub-Request-Message` with the recent admin DM message addressed to this lead. The server binds
the authenticated author, action, target, validated payload and revision, then consumes the delegation
inside the change transaction. Click-required requests return `confirmation_required`; the owner confirms
the returned delegation or action through the confirmation endpoint, then the lead retries the exact request.

Protected targets are the coordinator, the crewhub lead, a protected agent, the postman and the team probe. Every delegated
mutation of a protected target additionally takes `Crewhub-Owner-Ticket`, a ticket ID or display key.
Legacy JSON bodies are unchanged. The header is ignored for humans and ordinary agent keys. Invalid shapes
are refused without echoing the value. The ticket must exist, be open and unarchived, and name the target:
the owner created the ticket with the target in its title/body or assigned to it, or wrote a normal comment
naming the target. An unrelated owner ticket does not suffice. The ticket reference is part of the delegation
payload hash and is rechecked inside the mutation transaction. An explicit, bound, expiring, single-use owner
confirmation is required in addition to the ticket, including for `start` actions. Actions use their existing
`ticketId` JSON field for this evidence.

`crewhub admin request PATCH /api/agents/loop-lead --body-file change.json --message <message-id> --ticket CL-58`
sends these headers. Never include a credential in a command argument or body. Generate the separate admin
credential with the key script into the secrets directory; it prints the path only and seals the file to 0400.

The API is same-origin. The existing HostOriginGuard rejects disallowed Origin values, including Bearer
requests, before route handling; there is no permissive CORS middleware or new origin/header allowance.
This header does not bypass the origin guard, authentication, scope, delegation, ticket or confirmation checks.
Mutation events carry `onBehalfOf` and `delegationId`; the mutation's own audit row stores the same verified
attribution. Actions are validated and recorded only. Execution belongs to AG7a.

Protection also follows indirect targets. Editing a profile affects every agent currently using it;
a role-wide policy affects all matching profile/role members, and an account policy affects all lanes
using that account. The server resolves this set before binding and resolves it again inside the mutation
transaction. A newly affected protected agent also needs live owner-ticket evidence and an explicit click.
The ticket must cover every protected agent affected. Deleted comments do not count as owner evidence.
Agent edit and membership responses apply the same sensitive-field filter as `GET /agents`; permission
to mutate never grants permission to read key metadata or rights.

Prepared delegations never fall back to ordinary agent rights. The change transaction revalidates
the live lead flag, enabled principal and the exact authenticated admin credential; transfer, disable
or revocation after preflight refuses the mutation without consuming the delegation or recording a
delegated change. Restricted project fields require a successfully verified transaction grant.
