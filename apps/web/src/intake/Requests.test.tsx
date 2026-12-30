import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, test, vi } from "vitest";
import { ApiError, api as http } from "../api/client";
import { intakeClient } from "../api/intake";
import type { IntakeDamagedOut, IntakeProjectOut, IntakeRequestOut, IntakeTriageOut } from "../api/types";
import { IntakeAccess } from "./Directory";
import { Intake, type Work } from "./Intake";
import { ClosedRequest, Inbox, Requests } from "./Requests";
import { Policies } from "./Settings";

const project: IntakeProjectOut = {
  projectId: "design", active: true, slug: "design", name: "Design", pages: ["requests"], reviewTargets: [], reviewKeys: {}, waiting: 0, classified: 0, held: 0, secondPersonMissing: false, choose: false, standstill: null, unmarked: null, classes: {},
  canSubmit: true, canReply: true, canClassify: false, canDecline: false, destinations: [],
};

function request(requestId: string, revision: number, accepted = false): IntakeRequestOut {
  return {
    requestId, body: "Which label?", files: [], reason: null, messages: [], comesFrom: null, resolution: null, ticket: null, gone: { erased: null, files: [], traces: false, failed: null, stays: { text: false, files: 0, name: false } },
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
  const page = (data: IntakeRequestOut[]) => <MemoryRouter><IntakeAccess.Provider value={project}>
    <Requests rows={data} work={work} />
  </IntakeAccess.Provider></MemoryRouter>;
  const view = render(page(rows));
  return { view, calls, refresh: (data: IntakeRequestOut[]) => view.rerender(page(data)) };
}

test("a draft from triage needs review before becoming a moderated follow-up even with hidden ticket details", () => {
  const { view, calls, refresh } = personal([request("R1", 1)]);
  const reply = view.getByLabelText("Reply to the team");
  fireEvent.change(reply, { target: { value: "Totals" } });
  refresh([request("R1", 2, true)]);
  expect(reply).toHaveValue("Totals");
  expect(view.getByText("A triager reads your reply first. Only if they keep it with the ticket, everybody who can open the ticket can read it, with its files.")).toBeInTheDocument();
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
    request: request("R1", 1), requester: "Morgan", leadState: "asked", erase: null, eraseOnly: false, notes: [], classes: [], refused: [], needsSensitive: [], needsOther: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null, own: false, answer: null,
    pending: null, proposal: null, answered: false, evidence: [], waitingModeration: [],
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
    request: request("R1", 1), requester: "Morgan", leadState: "review", erase: null, eraseOnly: false, notes: [], classes: ["copy", "database"], refused: ["database"], needsSensitive: [], needsOther: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null, own: false, answer: null,
    pending: null, proposal: null, answered: false, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 },
  };
  const page = (refused: string[]) => <IntakeAccess.Provider value={{ ...project, canClassify: true, canDecline: true, destinations: ["planned"] }}>
    <Inbox rows={[{ ...item, refused }]} work={work} />
  </IntakeAccess.Provider>;
  const view = render(page(["database"]));
  expect(view.getByText(/database was refused at some time since this request got that class\..*There are two ways: change the classes, and a second person confirms it, or decline the request/)).toBeInTheDocument();
  expect(view.queryByText("Accept into Planned")).toBeNull();
  view.rerender(page([]));
  expect(view.getByText("Accept into Planned")).toBeInTheDocument();
});

test.each([
  ["unanswered", /^The lead gave no answer/],
  ["lead_failed", /^The lead could not assess this request/],
] as const)("%s: the page says whether a lead failed or nobody answered", (leadState, says) => {
  const { work } = transport();
  const item: IntakeTriageOut = {
    request: request("R1", 1), requester: "Morgan", leadState, erase: null, eraseOnly: false, notes: [], classes: [], refused: [], needsSensitive: [], own: false, needsOther: false, answer: null, proposal: null, answered: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null,
    pending: null, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 },
  };
  const view = render(<IntakeAccess.Provider value={project}><Inbox rows={[item]} work={work} /></IntakeAccess.Provider>);
  expect(view.getByText(says)).toBeInTheDocument();
});

test("a class only a sensitive reviewer may accept: the page names the role, and there is no Accept", () => {
  const { work } = transport();
  const item: IntakeTriageOut = {
    request: request("R1", 1), requester: "Morgan", leadState: "review", erase: null, eraseOnly: false, notes: [], classes: ["money"], refused: [], needsSensitive: ["money"], needsOther: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null, own: false, answer: null,
    pending: null, proposal: null, answered: false, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 },
  };
  const page = (needsOther: boolean) => <IntakeAccess.Provider value={{ ...project, canClassify: true, canDecline: true, destinations: ["planned"] }}>
    <Inbox rows={[{ ...item, needsOther }]} work={work} />
  </IntakeAccess.Provider>;
  const view = render(page(false));
  expect(view.getByText(/about money\. Only a person with the roles Triager and Sensitive reviewer can accept it, who did not ask for it or name its classes/)).toBeInTheDocument();
  expect(view.queryByText("Accept into Planned")).toBeNull();
  expect(view.getByText("Decline")).toBeInTheDocument();
  view.rerender(page(true));
  expect(view.getByText(/You named or proposed classes for this request, and it is about money/)).toBeInTheDocument();
  expect(view.queryByText("Accept into Planned")).toBeNull();
});

test("whoever asked for it does not name its classes: the page says who does, and the other forms stay", () => {
  const { work } = transport();
  const item: IntakeTriageOut = {
    request: request("R1", 1), requester: "Morgan", leadState: "waiting", erase: null, eraseOnly: false, notes: [], classes: [], refused: [], needsSensitive: [], needsOther: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null, own: true, answer: null,
    pending: null, proposal: null, answered: false, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 },
  };
  const page = (own: boolean) => <IntakeAccess.Provider value={{ ...project, canClassify: true, canDecline: true, destinations: ["planned"] }}>
    <Inbox rows={[{ ...item, own }]} work={work} />
  </IntakeAccess.Provider>;
  const view = render(page(true));
  expect(view.queryByText("Enter classes")).toBeNull();
  expect(view.getByText("You asked for this yourself, so the lead or another triager names its classes.")).toBeInTheDocument();
  for (const form of ["Ask a question", "Write a note", "Decline"]) expect(view.getByText(form)).toBeInTheDocument();
  view.rerender(page(false));
  expect(view.getByText("Enter classes")).toBeInTheDocument();
  expect(view.queryByText(/You asked for this yourself/)).toBeNull();
});

test("whoever asked for it does not decide on their own later reply: the page says who does", () => {
  const { work } = transport();
  const row = request("R1", 2);
  row.messages = [{ revision: 2, author: "Morgan", body: "Also in green", files: [], outcome: null }];
  const item: IntakeTriageOut = {
    request: row, requester: "Morgan", leadState: "review", erase: null, eraseOnly: false, notes: [], classes: ["copy"], refused: [], needsSensitive: [], needsOther: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null, own: true, answer: null,
    pending: null, proposal: null, answered: false, evidence: [], waitingModeration: [2],
    scope: { projectId: project.projectId, requestId: "R1", revision: 2, promptRevision: 1, policyRevision: 1 },
  };
  const view = render(<Inbox rows={[item]} work={work} />);
  expect(view.queryByText("Keep with the ticket")).toBeNull();
  expect(view.getByText("You wrote this yourself, so another triager decides whether it is kept with the ticket.")).toBeInTheDocument();
  view.rerender(<Inbox rows={[{ ...item, own: false }]} work={work} />);
  expect(view.getByText("Keep with the ticket")).toBeInTheDocument();
});

test("a reply after the acceptance: keep it, make it a new request, or say no with a reason; both sides read what was chosen", () => {
  const { calls, work } = transport();
  const row = request("R1", 3, true);
  row.messages = [{ revision: 3, author: "Morgan", body: "Also change the database", files: [], outcome: null }];
  const scope = { projectId: project.projectId, requestId: "R1", revision: 3, promptRevision: 1, policyRevision: 1 };
  const item: IntakeTriageOut = {
    request: row, requester: "Morgan", leadState: "closed", erase: null, eraseOnly: false, notes: [], classes: ["ui"], refused: [], needsSensitive: [], needsOther: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null, own: false, answer: null,
    pending: null, proposal: null, answered: false, evidence: [], waitingModeration: [3], scope,
  };
  const view = render(<Inbox rows={[item]} work={work} />);
  fireEvent.click(view.getByText("Keep with the ticket"));
  fireEvent.click(view.getByText("Make it a new request"));
  const why = view.getByLabelText("Why not? The requester reads this.");
  expect(why).not.toBeVisible();
  const [open, send] = view.getAllByText("Say no");
  fireEvent.click(open);
  fireEvent.change(why, { target: { value: "Not this year" } });
  fireEvent.click(send);
  expect(calls).toEqual([
    ["POST", "/api/intake/design/followups", { scope, replyRevision: 3 }],
    ["POST", "/api/intake/design/followups/new", { scope, replyRevision: 3 }],
    ["POST", "/api/intake/design/followups/refuse", { scope, replyRevision: 3, reason: "Not this year" }],
  ]);

  type Said = NonNullable<IntakeRequestOut["messages"][number]["outcome"]>;
  const chosen = (said: Partial<Said>): IntakeRequestOut => ({ ...row, messages: [{ ...row.messages[0], outcome: { kind: "new", key: null, reason: null, by: null, byMe: false, at: "2026-12-23T18:00:00Z", ...said } }] });
  view.rerender(<Inbox rows={[{ ...item, waitingModeration: [], request: chosen({ key: "R7", by: "Mira" }) }]} work={work} />);
  expect(view.getByText("This reply became request R7.").parentElement).toHaveTextContent("Mira");
  expect(view.queryByText("Make it a new request")).toBeNull();
  const no = { kind: "refused", reason: "Not this year", by: "Mira" } as const;
  for (const [byMe, line] of [[true, "You said no to this reply."], [false, "Mira said no to this reply."]] as const) {
    view.rerender(<Inbox rows={[{ ...item, waitingModeration: [], request: chosen({ ...no, byMe }) }]} work={work} />);
    expect(view.getAllByText(/ said no to this reply/).map((shown) => shown.textContent)).toEqual([line]);
    expect(view.getByText("Not this year")).toBeInTheDocument();
  }
  view.unmount();

  const { view: own, refresh } = personal([chosen({ key: "R7" })]);
  expect(own.getByText(/so it is a request of its own now: R7\. .* send them again there/)).toBeInTheDocument();
  expect(own.getByText("Something else, or more than you asked for? Send a new request.")).toBeInTheDocument();
  refresh([chosen({ kind: "refused", reason: "Not this year" })]);
  expect(own.getByText("The team said no to this reply: Not this year")).toBeInTheDocument();
  refresh([{ ...request("R7", 1), comesFrom: { key: "R1", by: null, at: "2026-12-23T18:00:00Z" } }]);
  expect(own.getByText("This comes from your reply to R1.")).toBeInTheDocument();
});

test("a request whose ticket was rejected later never reads as done or accepted, with the ticket and without it", () => {
  const row: IntakeRequestOut = { ...request("R1", 4, true), resolution: "rejected" };
  const { view, refresh } = personal([row]);
  const says = () => {
    expect(view.getByText("The team accepted this request earlier and rejected it later.")).toBeInTheDocument();
    expect(view.getAllByText("Rejected").length).toBeGreaterThan(0);
    expect(view.queryByText(/^(Done|Accepted into)/)).toBeNull();
  };
  says();
  refresh([{ ...row, ticket: { key: "R1", title: "Labels", status: "done", priority: "normal", labels: [], assignee: null, milestone: null, body: "Which label?", discussion: [], followups: [] } }]);
  says();
});

test("the classes of the project are ticks, and a name with a capital is said before anything is sent", () => {
  const { calls, work } = transport();
  const item: IntakeTriageOut = {
    request: request("R1", 1), requester: "Morgan", leadState: "waiting", erase: null, eraseOnly: false, notes: [], classes: [], refused: [], needsSensitive: [], needsOther: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null, own: false, answer: null,
    pending: null, proposal: null, answered: false, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 },
  };
  const view = render(<IntakeAccess.Provider value={{ ...project, canClassify: true, classes: { copy: "allow", payments: "needs_human" } }}><Inbox rows={[item]} work={work} /></IntakeAccess.Provider>);
  fireEvent.click(view.getByText("Enter classes"));
  fireEvent.click(view.getByRole("checkbox", { name: /copy/ }));
  fireEvent.change(view.getByLabelText("Internal reason"), { target: { value: "Only words" } });
  const others = view.getByLabelText("Other classes, one per line");
  const form = others.closest("form")!;
  fireEvent.change(others, { target: { value: "Payments" } });
  fireEvent.submit(form);
  expect(view.getByRole("alert")).toHaveTextContent("Write payments instead of Payments.");
  expect(calls).toEqual([]);
  fireEvent.change(others, { target: { value: "colours" } });
  fireEvent.submit(form);
  expect(calls).toHaveLength(1);
  expect(calls[0]).toEqual(["POST", expect.any(String), expect.objectContaining({ classes: ["copy", "colours"], reason: "Only words" })]);
});

test("what the ticket copies from the request is read once, and an approved reply says that it is kept with the ticket", () => {
  const row = request("R1", 3, true);
  const reply = { revision: 3, author: "Morgan", body: "Also in green", files: [], outcome: null };
  row.messages = [reply];
  row.ticket = { key: "DES-1", title: "Labels", body: "Which  label?", status: "planned", priority: "normal", labels: [], assignee: null, milestone: null, discussion: [], followups: [reply] };
  const { view, refresh } = personal([row]);
  expect(view.getByText("The ticket")).toBeInTheDocument();
  expect(view.getAllByText(/Which\s+label\?/)).toHaveLength(1);
  expect(view.getAllByText("Also in green")).toHaveLength(1);
  expect(view.getByText("Kept with the ticket")).toBeInTheDocument();
  expect(view.getByText("Priority: Normal")).toBeInTheDocument();
  refresh([{ ...row, ticket: { ...row.ticket, title: "Green labels", body: "Make them green" } }]);
  expect(view.getByText("Green labels")).toBeInTheDocument();
  expect(view.getByText("Make them green")).toBeInTheDocument();
});

test("while a proposal waits a triager reads who proposed it and why, and is not told to check the classes", () => {
  const { work } = transport();
  const item: IntakeTriageOut = {
    request: request("R1", 1), requester: "Morgan", leadState: "review", erase: null, eraseOnly: false, notes: [], classes: ["database"], refused: [], needsSensitive: [], needsOther: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null, own: false, answer: null,
    pending: ["copy"], proposal: { classes: ["copy"], reason: "Only the heading changes", author: "Tess", mine: true }, answered: false, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 },
  };
  const view = render(<Inbox rows={[item]} work={work} />);
  expect(view.getByText("Proposed by you")).toBeInTheDocument();
  expect(view.getByText("Only the heading changes")).toBeInTheDocument();
  expect(view.queryByText(/Check the classification/)).toBeNull();
});

test("a request that cannot be read has a line with its number, also when nothing else waits", () => {
  const { work } = transport();
  const view = render(<Inbox rows={[]} unreadable={["AL-7"]} work={work} />);
  expect(view.getByText("AL-7 cannot be read. Tell an admin.")).toBeInTheDocument();
  expect(view.queryByText("No requests need triage.")).toBeNull();
});

test("whoever may erase a request that cannot be read has the same button there, with the same question", async () => {
  const { work } = transport();
  const post = vi.spyOn(http, "post").mockResolvedValue(undefined);
  const nothing = { erased: null, files: [], traces: false, failed: null, stays: { text: false, files: 0, name: false } };
  const one = { key: "AL-7", requestId: "r7", gone: nothing, erase: { projectId: "design", requestId: "r7", revision: 5, files: 2, became: [], cameFrom: null }, eraseOnly: false, ticket: true };
  const page = (damaged: IntakeDamagedOut[]) => <QueryClientProvider client={new QueryClient()}><Inbox rows={[]} unreadable={["AL-7", "AL-8"]} damaged={damaged} work={work} /></QueryClientProvider>;
  const view = render(page([one]));
  expect(view.getByText("AL-8 cannot be read. Tell an admin.")).toBeInTheDocument();
  fireEvent.click(view.getByText("Erase or remove…")); // one only: AL-8 is not theirs to erase
  expect(view.getByText(/Ticket AL-7 has its own copy/)).toBeInTheDocument();
  fireEvent.click(view.getByText("Erase for good"));
  expect(view.getByText("This cannot be undone. Erase it?")).toBeInTheDocument();
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(view.getByText("Confirm"));
  await waitFor(() => expect(post).toHaveBeenCalledWith("/api/intake/design/requests/r7/erase", { revision: 5, files: false }));
  view.rerender(page([{ ...one, erase: null, gone: { ...nothing, erased: { by: "Ada", at: "2026-12-23T10:00:00Z" } } }]));
  expect(view.getByText("The text was erased by Ada")).toBeInTheDocument();
  expect(view.queryByText("Erase or remove…")).toBeNull();
});

test("before publishing the page says how many open requests lose their classes, and nothing when there are none", () => {
  const { work } = transport();
  const page = (classified: number) => <IntakeAccess.Provider value={{ ...project, classified }}><Policies versions={[{ revision: 1, rules: { copy: "allow" }, author: "Mira", publishedAt: null }]} work={work} /></IntakeAccess.Provider>;
  const view = render(page(4));
  expect(view.getByText("When you publish, 4 open requests lose their classes. A triager enters them again.")).toBeInTheDocument();
  view.rerender(page(1));
  expect(view.getByText("When you publish, 1 open request loses its classes. A triager enters them again.")).toBeInTheDocument();
  view.rerender(page(0));
  expect(view.queryByText(/loses? (its|their) classes/)).toBeNull();
});

test("who sets a class to Refuse reads before publishing that open requests keep it", () => {
  const { work } = transport();
  const view = render(<Policies versions={[{ revision: 1, rules: { copy: "allow" }, author: "Mira", publishedAt: null }]} work={work} />);
  expect(view.queryByText(/stay refused/)).toBeNull();
  fireEvent.change(view.getByLabelText("copy"), { target: { value: "refuse" } });
  expect(view.getByText(/open requests with the class copy are refused, and stay refused when you make this rule looser later, until a second person confirms other classes/)).toBeInTheDocument();
});

test("before a class is named: what this request keeps, and that nobody would be left; after accepting: that it was their own", () => {
  const { work } = transport();
  const item: IntakeTriageOut = {
    request: request("R1", 1), requester: "Morgan", leadState: "waiting", erase: null, eraseOnly: false, notes: [], classes: [], refused: [], needsSensitive: [], needsOther: false, kept: { database: "refuse" }, nobody: false, nobodyAfter: true, accepted: null, own: false, answer: null,
    pending: null, proposal: null, answered: false, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 },
  };
  const view = render(<IntakeAccess.Provider value={{ ...project, canClassify: true, classes: { copy: "allow", database: "allow" } }}><Inbox rows={[item]} work={work} /></IntakeAccess.Provider>);
  expect(view.getByText("Refuse, for this request")).toBeInTheDocument();
  expect(view.getAllByText("Allow")).toHaveLength(1);
  expect(view.getByText(/also ordinary ones, nobody in this project is left who can accept this request/)).toBeInTheDocument();
  view.rerender(<ClosedRequest item={{ ...item, accepted: { author: "Morgan", at: "2026-12-23T10:00:00.000Z", own: true } }} />);
  expect(view.getAllByText("Accepted by Morgan, who also asked for it").length).toBeGreaterThan(0);
});

test("looser rules and a missing second person are said before publishing, with the number", () => {
  const { work } = transport();
  const view = render(<IntakeAccess.Provider value={{ ...project, held: 3, secondPersonMissing: true }}><Policies versions={[{ revision: 1, rules: { copy: "allow", money: "refuse" }, author: "Mira", publishedAt: null }]} work={work} /></IntakeAccess.Provider>);
  expect(view.getByText(/Nobody in this project has the role Sensitive reviewer.*Open requests with such a class: 3\./)).toBeInTheDocument();
  expect(view.queryByText(/less is asked/)).toBeNull();
  fireEvent.click(view.getByText("Remove money"));
  expect(view.getByText(/less is asked for money, but not for the open requests.*: 3\./)).toBeInTheDocument();
});

test("withdraw, and taking a proposal back, are asked once more before anything is sent", () => {
  const { view, calls, refresh } = personal([request("R1", 1)]);
  fireEvent.click(view.getByText("Withdraw"));
  expect(view.getByText(/Nothing is deleted: the team can still read the text and the files\./)).toBeInTheDocument();
  expect(calls).toEqual([]);
  fireEvent.click(view.getByText("Confirm"));
  expect(calls).toEqual([["POST", "/api/intake/design/requests/R1/withdraw", undefined]]);
  refresh([request("R1", 2, true)]);
  expect(view.queryByText("Withdraw")).toBeNull();
  view.unmount();
  const { calls: triage, work } = transport();
  const scope = { projectId: project.projectId, requestId: "R1", revision: 1, promptRevision: 1, policyRevision: 1 };
  const page = (mine: boolean) => <Inbox work={work} rows={[{
    request: request("R1", 1), requester: "Morgan", leadState: "review", erase: null, eraseOnly: false, notes: [], classes: ["database"], refused: [], needsSensitive: [], needsOther: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null, own: false, answer: null,
    pending: ["copy"], proposal: { classes: ["copy"], reason: "Only the heading changes", author: "Tess", mine }, answered: false, evidence: [], waitingModeration: [], scope,
  }]} />;
  const inbox = render(page(false));
  expect(inbox.queryByText("Take back")).toBeNull();
  inbox.rerender(page(true));
  fireEvent.click(inbox.getByText("Take back"));
  expect(inbox.getByText(/so you cannot be the second person for this request/)).toBeInTheDocument();
  fireEvent.click(inbox.getByText("Confirm"));
  expect(triage).toEqual([["POST", "/api/intake/design/retractions", scope]]);
});

test.each([
  ["unsupported_media_type", "no", null, "Attach a picture"],
  ["unavailable", "Nothing can be changed: try later.", { reason: "standstill" }, "Nothing can be changed: try later."],
  ["unavailable", "The folder of the files is not there", null, "crewhub cannot store files now"],
] as const)("a refused file is named, and the page says that it is not sent (%s)", async (code, message, detail, said) => {
  const work: Work = { busy: false, upload: () => Promise.reject(new ApiError(415, code, message, detail)), run() {} };
  const view = render(<MemoryRouter><IntakeAccess.Provider value={project}><Requests rows={[]} work={work} /></IntakeAccess.Provider></MemoryRouter>);
  fireEvent.change(view.getByTestId("intake-files"), { target: { files: [new File(["x"], "house.exe")] } });
  expect(await view.findByRole("alert")).toHaveTextContent("house.exe is not attached and will not be sent. " + said);
});

test("with Intake off a triager reads everything and finds no button or field", () => {
  const { work } = transport();
  const file = { id: "at_1", filename: "week.csv", mime: "text/csv", size: 3, url: "/api/intake/design/requests/R1/files/at_1" };
  const item: IntakeTriageOut = {
    request: { ...request("R1", 1), files: [file] }, requester: "Morgan", leadState: "waiting", erase: null, eraseOnly: false,
    notes: [{ revision: 2, author: "Mira", body: "Ask finance", files: [], outcome: null }], classes: ["copy"], refused: [], needsSensitive: [], needsOther: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null, own: false, answer: null,
    pending: null, proposal: null, answered: false, evidence: [], waitingModeration: [],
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
    request: request("R1", 1), requester: "Morgan", leadState: "waiting", erase: null, eraseOnly: false, notes: [], classes: [], refused: [], needsSensitive: [], needsOther: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null, own: false, answer: null,
    pending: null, proposal: null, answered: false, evidence: [], waitingModeration: [],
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
  const view = render(panel("design"), { wrapper: MemoryRouter });
  for (const label of ["Title", "What would you like to change?", "Reply to the team"]) {
    fireEvent.change(view.getByLabelText(label), { target: { value: "For Design" } });
  }
  view.rerender(panel("support"));
  expect(view.queryByDisplayValue("For Design")).toBeNull();
  expect(view.getByText("Submit request")).toBeEnabled();
  expect(view.getByText("Send reply")).toBeEnabled();
});

test("a project admin who is no triager reads the words and has only the button to erase", () => {
  const { work } = transport();
  const row = request("R1", 2);
  row.messages = [{ revision: 2, author: "Morgan", body: "Also in green", files: [], outcome: null }];
  const item: IntakeTriageOut = {
    request: row, requester: "Morgan", leadState: null, eraseOnly: true, notes: [{ revision: 3, author: "Jo", body: "A note", files: [], outcome: null }],
    erase: { projectId: project.projectId, requestId: "R1", revision: 3, files: 0, became: [], cameFrom: null },
    classes: [], refused: [], needsSensitive: [], needsOther: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null, own: false, answer: null,
    pending: null, proposal: null, answered: false, evidence: [], waitingModeration: [],
    scope: { projectId: project.projectId, requestId: "R1", revision: 3, promptRevision: 0, policyRevision: 0 },
  };
  const unseen = "The reasons and what the lead quoted go too. You do not see those here.";
  const page = (eraseOnly: boolean) => <IntakeAccess.Provider value={project}><Inbox rows={[{ ...item, eraseOnly, leadState: eraseOnly ? null : "review" }]} work={work} /></IntakeAccess.Provider>;
  const client = new QueryClient();
  const view = render(page(true), { wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider> });
  for (const words of ["Also in green", "A note"]) expect(view.getByText(words)).toBeInTheDocument();
  expect(view.getAllByRole("button").map((button) => button.textContent)).toEqual(["Erase or remove…"]);
  for (const form of ["Ask a question", "Write a note", "Decline", "Enter classes"]) expect(view.queryByText(form)).toBeNull();
  expect(view.queryByText(/^Waits for/)).toBeNull();
  fireEvent.click(view.getByText("Erase or remove…"));
  expect(view.getByText(unseen)).toBeInTheDocument();
  view.rerender(page(false));
  expect(view.queryByText(unseen)).toBeNull();
  expect(view.getByText("Ask a question")).toBeInTheDocument();
});
