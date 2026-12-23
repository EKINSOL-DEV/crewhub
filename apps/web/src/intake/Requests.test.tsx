import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render } from "@testing-library/react";
import { expect, test } from "vitest";
import { intakeClient } from "../api/intake";
import type { IntakeProjectOut, IntakeRequestOut, IntakeTriageOut } from "../api/types";
import { IntakeAccess } from "./Directory";
import { Intake, type Work } from "./Intake";
import { Inbox, Requests } from "./Requests";

const project: IntakeProjectOut = {
  projectId: "design", active: true, slug: "design", name: "Design", pages: ["requests"], reviewTargets: [],
  canSubmit: true, canReply: true, canClassify: false, canDecline: false, destinations: [],
};

function request(requestId: string, revision: number, accepted = false): IntakeRequestOut {
  return {
    requestId, body: "Which label?", files: [], reason: null, messages: [], ticket: null,
    view: {
      version: 1, key: requestId, title: "Labels", revision,
      outcome: accepted ? { status: "accepted", destination: "planned" } : { status: "intake" },
    },
  };
}

function transport() {
  const calls: unknown[] = [];
  const api = intakeClient(project.projectId, async <T,>(method: string, path: string, body?: unknown) => {
    calls.push([method, path, body]);
    return undefined as T;
  });
  const work: Work = { busy: false, upload: api.upload, run(task, form) { void task(api); form?.reset(); } };
  return { calls, work };
}

function personal(rows: IntakeRequestOut[]) {
  const { calls, work } = transport();
  const page = (data: IntakeRequestOut[]) => <IntakeAccess.Provider value={project}>
    <Requests rows={data} work={work} />
  </IntakeAccess.Provider>;
  const view = render(page(rows));
  return { view, calls, refresh: (data: IntakeRequestOut[]) => view.rerender(page(data)) };
}

test("a draft from triage needs review before becoming a moderated follow-up even with hidden ticket details", () => {
  const { view, calls, refresh } = personal([request("R1", 1)]);
  const reply = view.getByLabelText("Reply to the team");
  fireEvent.change(reply, { target: { value: "Totals" } });
  refresh([request("R1", 2, true)]);
  expect(reply).toHaveValue("Totals");
  expect(view.getByText("A triager reviews replies before they appear on the ticket.")).toBeInTheDocument();
  expect(view.getByText("Send reply")).toBeDisabled();
  fireEvent.submit(reply.closest("form")!);
  expect(calls).toEqual([]);
  fireEvent.click(view.getByText("Use draft for this version"));
  expect(calls).toEqual([]);
  fireEvent.click(view.getByText("Send reply"));
  expect(calls).toEqual([["POST", "/api/intake/design/requests/R1/reply", { revision: 2, body: "Totals", attachmentIds: [] }]]);
  refresh([request("R1", 3, true)]);
  expect(reply).toHaveValue("");
  expect(view.queryByText("Use draft for this version")).toBeNull();
});

function requesterRefresh() {
  const { view, calls, refresh } = personal([request("R1", 1), request("R2", 4)]);
  const [first, second] = view.getAllByLabelText("Reply to the team");
  fireEvent.change(first, { target: { value: "One" } });
  fireEvent.change(second, { target: { value: "Two" } });
  refresh([request("R2", 4), request("R1", 2)]);
  fireEvent.submit(second.closest("form")!);
  expect(calls).toEqual([["POST", "/api/intake/design/requests/R2/reply", { revision: 4, body: "Two", attachmentIds: [] }]]);
  fireEvent.click(view.getByText("Use draft for this version"));
  refresh([request("R1", 3)]);
  fireEvent.change(first, { target: { value: "Updated" } });
  fireEvent.submit(first.closest("form")!);
  expect(calls).toHaveLength(1);
  fireEvent.change(first, { target: { value: "" } });
  fireEvent.change(first, { target: { value: "Fresh reply" } });
  fireEvent.submit(first.closest("form")!);
  expect(calls[1]).toEqual(["POST", "/api/intake/design/requests/R1/reply", { revision: 3, body: "Fresh reply", attachmentIds: [] }]);
  fireEvent.change(view.getByLabelText("Title"), { target: { value: "Totals" } });
  fireEvent.change(view.getByLabelText("What would you like to change?"), { target: { value: "Show totals" } });
  fireEvent.click(view.getByText("Submit request"));
  expect(calls[2]).toEqual(["POST", "/api/intake/design/requests", { title: "Totals", body: "Show totals", attachmentIds: [] }]);
  view.unmount();
}

test("one form is open at a time, and what was typed is still there after closing it", () => {
  const { calls, work } = transport();
  const item: IntakeTriageOut = {
    request: request("R1", 1), requester: "Morgan", leadState: "asked", notes: [], classes: [], refused: [], needsSensitive: [], needsOther: false, own: false, answer: null,
    pending: null, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 },
  };
  const view = render(<IntakeAccess.Provider value={{ ...project, canClassify: true, canDecline: true }}><Inbox rows={[item]} work={work} /></IntakeAccess.Provider>);
  expect(view.getByText("R1 · Labels").closest("summary")).toHaveTextContent("Waits for an answer from the requester");
  const reason = view.getByLabelText("Public reason for declining");
  expect(reason).not.toBeVisible();
  fireEvent.click(view.getByText("R1 · Labels").closest("summary")!);
  fireEvent.click(view.getByText("Decline"));
  expect(reason).toBeVisible();
  fireEvent.change(reason, { target: { value: "One font for everything" } });
  fireEvent.click(view.getByText("Ask a question"));
  expect(reason).not.toBeVisible();
  expect(view.getByLabelText("Public question")).toBeVisible();
  fireEvent.click(view.getByText("Decline"));
  expect(reason).toHaveValue("One font for everything");
  fireEvent.click(view.getByText("Decline request"));
  expect(calls).toHaveLength(1);
  expect(reason).not.toBeVisible();
});

test("a class the project refuses: the page says so, and there is no Accept", () => {
  const { work } = transport();
  const item: IntakeTriageOut = {
    request: request("R1", 1), requester: "Morgan", leadState: "review", notes: [], classes: ["copy", "database"], refused: ["database"], needsSensitive: [], needsOther: false, own: false, answer: null,
    pending: null, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 },
  };
  const page = (refused: string[]) => <IntakeAccess.Provider value={{ ...project, canClassify: true, canDecline: true, destinations: ["planned"] }}>
    <Inbox rows={[{ ...item, refused }]} work={work} />
  </IntakeAccess.Provider>;
  const view = render(page(["database"]));
  expect(view.getByText(/This project refuses database, so this request cannot be accepted/)).toBeInTheDocument();
  expect(view.queryByText("Accept into Planned")).toBeNull();
  view.rerender(page([]));
  expect(view.getByText("Accept into Planned")).toBeInTheDocument();
});

test("a class only a sensitive reviewer may accept: the page names the role, and there is no Accept", () => {
  const { work } = transport();
  const item: IntakeTriageOut = {
    request: request("R1", 1), requester: "Morgan", leadState: "review", notes: [], classes: ["money"], refused: [], needsSensitive: ["money"], needsOther: false, own: false, answer: null,
    pending: null, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 },
  };
  const page = (needsOther: boolean) => <IntakeAccess.Provider value={{ ...project, canClassify: true, canDecline: true, destinations: ["planned"] }}>
    <Inbox rows={[{ ...item, needsOther }]} work={work} />
  </IntakeAccess.Provider>;
  const view = render(page(false));
  expect(view.getByText(/Only somebody with the role Sensitive reviewer can accept a request about money/)).toBeInTheDocument();
  expect(view.queryByText("Accept into Planned")).toBeNull();
  expect(view.getByText("Decline")).toBeInTheDocument();
  view.rerender(page(true));
  expect(view.getByText(/You asked for this yourself, and it is about money/)).toBeInTheDocument();
  expect(view.queryByText("Accept into Planned")).toBeNull();
});

test("whoever asked for it does not name its classes: the page says who does, and the other forms stay", () => {
  const { work } = transport();
  const item: IntakeTriageOut = {
    request: request("R1", 1), requester: "Morgan", leadState: "waiting", notes: [], classes: [], refused: [], needsSensitive: [], needsOther: false, own: true, answer: null,
    pending: null, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 },
  };
  const page = (own: boolean) => <IntakeAccess.Provider value={{ ...project, canClassify: true, canDecline: true, destinations: ["planned"] }}>
    <Inbox rows={[{ ...item, own }]} work={work} />
  </IntakeAccess.Provider>;
  const view = render(page(true));
  expect(view.queryByText("Enter classes")).toBeNull();
  expect(view.getByText(/You asked for this yourself, so the lead or another triager names its classes\./)).toBeInTheDocument();
  for (const form of ["Ask a question", "Write a note", "Decline"]) expect(view.getByText(form)).toBeInTheDocument();
  view.rerender(page(false));
  expect(view.getByText("Enter classes")).toBeInTheDocument();
  expect(view.queryByText(/You asked for this yourself/)).toBeNull();
});

test("whoever asked for it does not decide on their own later reply: the page says who does", () => {
  const { work } = transport();
  const row = request("R1", 2);
  row.messages = [{ revision: 2, author: "Morgan", body: "Also in green", files: [] }];
  const item: IntakeTriageOut = {
    request: row, requester: "Morgan", leadState: "review", notes: [], classes: ["copy"], refused: [], needsSensitive: [], needsOther: false, own: true, answer: null,
    pending: null, evidence: [], waitingModeration: [2],
    scope: { projectId: project.projectId, requestId: "R1", revision: 2, promptRevision: 1, policyRevision: 1 },
  };
  const view = render(<Inbox rows={[item]} work={work} />);
  expect(view.queryByText("Show this reply on the ticket")).toBeNull();
  expect(view.getByText("You wrote this yourself, so another triager decides whether it is shown on the ticket.")).toBeInTheDocument();
  view.rerender(<Inbox rows={[{ ...item, own: false }]} work={work} />);
  expect(view.getByText("Show this reply on the ticket")).toBeInTheDocument();
});

test("with Intake off a triager reads everything and finds no button or field", () => {
  const { work } = transport();
  const file = { id: "at_1", filename: "week.csv", mime: "text/csv", size: 3, url: "/api/intake/design/requests/R1/files/at_1" };
  const item: IntakeTriageOut = {
    request: { ...request("R1", 1), files: [file] }, requester: "Morgan", leadState: "waiting",
    notes: [{ revision: 2, author: "Mira", body: "Ask finance", files: [] }], classes: ["copy"], refused: [], needsSensitive: [], needsOther: false, own: false, answer: null,
    pending: null, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 },
  };
  const view = render(<IntakeAccess.Provider value={{ ...project, active: false, pages: ["inbox"], canSubmit: false, canReply: false }}>
    <Inbox rows={[item]} work={work} />
  </IntakeAccess.Provider>);
  for (const text of [/Intake is off in this project/, "Which label?", "Ask finance", "copy"]) expect(view.getByText(text)).toBeInTheDocument();
  expect(view.getByRole("link", { name: /week\.csv/ })).toBeInTheDocument();
  expect(view.queryAllByRole("button")).toEqual([]);
  expect(view.queryAllByRole("textbox")).toEqual([]);
});

function triageRefresh() {
  const { calls, work } = transport();
  const item: IntakeTriageOut = {
    request: request("R1", 1), requester: "Morgan", leadState: "waiting", notes: [], classes: [], refused: [], needsSensitive: [], needsOther: false, own: false, answer: null,
    pending: null, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 },
  };
  const page = (scope: IntakeTriageOut["scope"]) =>
    <IntakeAccess.Provider value={{ ...project, canClassify: true }}>
      <Inbox rows={[{ ...item, scope, request: request(scope.requestId, scope.revision) }]} work={work} />
    </IntakeAccess.Provider>;
  const view = render(page(item.scope));
  const ask = view.getByLabelText("Public question");
  const note = view.getByLabelText("Private triage note");
  fireEvent.change(ask, { target: { value: "Which label?" } });
  fireEvent.change(note, { target: { value: "Check with the team" } });
  const policy = { ...item.scope, policyRevision: 2 };
  view.rerender(page(policy));
  expect(ask).toHaveValue("Which label?");
  expect(note).toHaveValue("Check with the team");
  expect(view.getByText("Ask requester")).toBeDisabled();
  expect(view.getByText("Save internal note")).toBeDisabled();
  fireEvent.submit(ask.closest("form")!);
  fireEvent.submit(note.closest("form")!);
  expect(calls).toEqual([]);
  fireEvent.click(view.getByText("Keep private note"));
  fireEvent.click(view.getByText("Save internal note"));
  expect(calls).toEqual([["POST", "/api/intake/design/notes", { scope: policy, body: "Check with the team", attachmentIds: [] }]]);
  expect(view.getByText("Ask requester")).toBeDisabled();
  fireEvent.click(view.getByText("Keep public question"));
  const noted = { ...policy, revision: 2 };
  view.rerender(page(noted));
  expect(view.getByText("Ask requester")).toBeDisabled();
  expect(note).toHaveValue("");
  fireEvent.click(view.getByText("Keep public question"));
  const prompt = { ...noted, promptRevision: 2 };
  view.rerender(page(prompt));
  expect(view.getByText("Ask requester")).toBeDisabled();
  fireEvent.click(view.getByText("Keep public question"));
  fireEvent.click(view.getByText("Ask requester"));
  expect(calls[1]).toEqual(["POST", "/api/intake/design/questions", { scope: prompt, body: "Which label?", attachmentIds: [] }]);
}

test("refresh keeps each draft tied to its request, current version and audience", () => {
  requesterRefresh();
  triageRefresh();
});

test("switching project clears both drafts even for matching request IDs and revisions", () => {
  const client = new QueryClient({ defaultOptions: { queries: { refetchOnMount: false, gcTime: Infinity } } });
  const page = { name: "requests" } as const;
  const panel = (id: string) => {
    const identity = JSON.stringify(["reader", id, page]);
    client.setQueryData(["intake", identity], { ...page, rows: [request("R1", 1)] });
    const api = intakeClient(id, () => { throw new Error("Unexpected request"); });
    return <QueryClientProvider client={client}>
      <IntakeAccess.Provider value={{ ...project, projectId: id }}>
        <Intake personId="reader" page={page} api={api} />
      </IntakeAccess.Provider>
    </QueryClientProvider>;
  };
  const view = render(panel("design"));
  for (const label of ["Title", "What would you like to change?", "Reply to the team"]) {
    fireEvent.change(view.getByLabelText(label), { target: { value: "For Design" } });
  }
  view.rerender(panel("support"));
  expect(view.queryByDisplayValue("For Design")).toBeNull();
  expect(view.getByText("Submit request")).toBeEnabled();
  expect(view.getByText("Send reply")).toBeEnabled();
});
