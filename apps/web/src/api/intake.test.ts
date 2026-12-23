import { expect, test } from "vitest";
import { intakeClient } from "./intake";

function fixture() {
  const calls: unknown[] = [];
  const client = intakeClient("design", async <T>(method: string, path: string, body?: unknown) => {
    calls.push([method, path, body]);
    return undefined as T;
  });
  return { client, calls };
}

const scope = { projectId: "design", requestId: "request", revision: 3, policyRevision: 1, promptRevision: 2 };

test("a private note, public question and requester reply never share an audience", async () => {
  const { client, calls } = fixture();
  await client.note({ scope, body: "Internal", attachmentIds: [] });
  await client.ask({ scope, body: "Which label?", attachmentIds: [] });
  await client.reply("request", { revision: 5, body: "Totals", attachmentIds: ["at_1"] });
  expect(calls).toEqual([
    ["POST", "/api/intake/design/notes", { scope, body: "Internal", attachmentIds: [] }],
    ["POST", "/api/intake/design/questions", { scope, body: "Which label?", attachmentIds: [] }],
    ["POST", "/api/intake/design/requests/request/reply", { revision: 5, body: "Totals", attachmentIds: ["at_1"] }],
  ]);
});

test("acceptance retains the reviewed destination and all three revisions", async () => {
  const { client, calls } = fixture();
  await client.accept({ scope, destination: "planned" });
  expect(calls).toEqual([["POST", "/api/intake/design/acceptances", { scope, destination: "planned" }]]);
});

test("preview carries only an example and draft, while restoring explicitly targets a published version", async () => {
  const { client, calls } = fixture();
  await client.preview({ text: "Draft", example: "database", revision: 3 });
  await client.restorePrompt({ revision: 3, sourceRevision: 1 });
  expect(calls).toEqual([
    ["POST", "/api/intake/design/prompts/preview", { text: "Draft", example: "database", revision: 3 }],
    ["POST", "/api/intake/design/prompts/restore", { revision: 3, sourceRevision: 1 }],
  ]);
});

test("owner notices keep their project and independent publication cursors", async () => {
  const { client, calls } = fixture();
  await client.notices("policy", 12);
  await client.notices("prompt");
  expect(calls).toEqual([
    ["GET", "/api/intake/design/owner-notices?setting=policy&before=12", undefined],
    ["GET", "/api/intake/design/owner-notices?setting=prompt", undefined],
  ]);
});

test("the ticket reads only reviewed follow-ups from its own Intake project", async () => {
  const { client, calls } = fixture();
  await client.ticketFollowups("T#2");
  expect(calls).toEqual([["GET", "/api/intake/design/tickets/T%232/follow-ups", undefined]]);
});
