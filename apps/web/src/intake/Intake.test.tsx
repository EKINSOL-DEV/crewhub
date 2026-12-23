import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { ApiError } from "../api/client";
import { intakeClient } from "../api/intake";
import { Intake } from "./Intake";

afterEach(() => { vi.useRealTimers(); });

function openView(
  page: { name: "prompts" | "visibility" } | { name: "review"; requestId: string },
  data: object, read: () => unknown, write: () => unknown,
) {
  vi.useFakeTimers();
  const client = new QueryClient({ defaultOptions: { queries: { refetchOnMount: false, gcTime: Infinity } } });
  client.setQueryData(["intake", JSON.stringify(["reader", "design", page])], data);
  const api = intakeClient("design", async <T,>(method: string) => (method === "GET" ? read() : write()) as T);
  const view = render(<QueryClientProvider client={client}>
    <Intake personId="reader" page={page} api={api} />
  </QueryClientProvider>);
  const click = async (label: string) => {
    await act(async () => {
      fireEvent.click(view.getByText(label));
      await vi.advanceTimersByTimeAsync(0);
    });
  };
  return { view, click };
}

test("a reviewer can reload a new correction for the same request without repeating the old one", async () => {
  const correction = (revision: number) => ({
    scope: { projectId: "design", requestId: "R1", policyRevision: 1, promptRevision: 1, revision },
    key: "DE-6", title: "Labels", body: "Text " + revision, files: [], messages: [], hasNotes: true, author: "Reviewer", before: ["sensitive"], after: ["copy"], reason: "Proposal " + revision,
  });
  const page = { name: "review", requestId: "R1" } as const;
  const confirm = vi.fn(() => 3);
  let current = correction(2);
  const { view, click } = openView(page, { name: page.name, proposal: current }, () => current, confirm);
  expect(view.getByText("Proposed by Reviewer")).toBeInTheDocument();
  expect(view.getByRole("heading", { name: "DE-6 · Labels" })).toBeInTheDocument();
  await click("Confirm correction");
  expect(view.getByText("Correction confirmed")).toBeInTheDocument();
  expect(view.queryByText("Confirm correction")).toBeNull();
  await click("Reload");
  expect(view.queryByText("Confirm correction")).toBeNull();
  current = correction(4);
  await click("Reload");
  expect(view.getByText("Proposal 4")).toBeInTheDocument();
  expect(view.queryByText("Correction confirmed")).toBeNull();
  expect(view.getByText("Confirm correction")).toBeEnabled();
  expect(confirm).toHaveBeenCalledTimes(1);
});

test("a second person who says no while the request changed reads the new text first, and nothing was sent", async () => {
  const at = (revision: number) => ({
    scope: { projectId: "design", requestId: "R1", policyRevision: 1, promptRevision: 1, revision }, key: "DE-6", title: "Labels",
    body: "Text " + revision, files: [], messages: [], hasNotes: true, author: "Reviewer", before: ["sensitive"], after: ["copy"], reason: "Only a word",
  });
  const page = { name: "review", requestId: "R1" } as const;
  let current = at(2);
  const write = vi.fn<() => unknown>(() => { current = at(4); throw new ApiError(409, "version_conflict", "changed"); });
  const { view, click } = openView(page, { name: page.name, proposal: current }, () => current, write);
  expect(view.getByText(/also wrote internal notes/)).toBeInTheDocument();
  await click("Say no");
  fireEvent.change(view.getByLabelText(/Why not/), { target: { value: "It is about money" } });
  await click("Send your no");
  expect(view.getByRole("alert")).toHaveTextContent("nothing was sent");
  expect(view.getByText("Text 4")).toBeInTheDocument();
  expect(view.getByLabelText(/Why not/)).toHaveValue("It is about money");
  write.mockImplementation(() => 5);
  await click("Send your no");
  expect(view.getByText("You said no. The classes stay as they were.")).toBeInTheDocument();
  expect(view.queryByRole("alert")).toBeNull();
});

test("while nothing can be changed the server's sentence is read and what was typed stays", async () => {
  const said = "This cannot be done just now. Try again later.";
  const page = { name: "review", requestId: "R1" } as const;
  const proposal = {
    scope: { projectId: "design", requestId: "R1", policyRevision: 1, promptRevision: 1, revision: 2 }, key: "DE-6", title: "Labels",
    body: "Text", files: [], messages: [], hasNotes: false, author: "Reviewer", before: ["sensitive"], after: ["copy"], reason: "Only a word",
  };
  const { view, click } = openView(page, { name: page.name, proposal }, () => proposal, () => { throw new ApiError(503, "unavailable", said, { reason: "standstill" }); });
  await click("Say no");
  fireEvent.change(view.getByLabelText(/Why not/), { target: { value: "It is about money" } });
  await click("Send your no");
  expect(view.getByRole("alert")).toHaveTextContent(said);
  expect(view.getByLabelText(/Why not/)).toHaveValue("It is about money");
});

test("reloading a prompt drops advice from the previous lead or rules but preserves the edited draft", async () => {
  const settings = { defaultText: "Default", safety: "Safety", versions: [] };
  const draft = "Explain weekly totals";
  const { click, view } = openView({ name: "prompts" }, { name: "prompts", settings }, () => settings,
    () => ({ draft: { result: "classes", evidence: [{ name: "copy", quote: "weekly totals" }] }, current: { result: "ask", evidence: [] } }));
  fireEvent.change(view.getByLabelText("Instructions for the project lead"), { target: { value: draft } });
  expect(view.getByText("Publish instructions")).toBeDisabled(); /* nobody saw what this text does */
  await click("Preview draft");
  expect(view.getAllByText("Suggested classes")).toHaveLength(5);
  expect(view.getAllByText("Different")).toHaveLength(5);
  expect(view.getByText("Publish instructions")).toBeEnabled();
  await click("Reload");
  expect(view.queryByText("Suggested classes")).toBeNull();
  expect(view.getByText("Publish instructions")).toBeDisabled();
  expect(view.getByDisplayValue(draft)).toBeEnabled();
  await click("Preview draft");
  expect(view.getAllByText("Suggested classes")).toHaveLength(5);
});

test("a refusal that says what a person can do is read in the server's words, any other is not", async () => {
  const said = "In this project you cannot make a ticket directly in Planned. That needs the right to plan.";
  const page = { name: "review", requestId: "R1" } as const;
  const proposal = {
    scope: { projectId: "design", requestId: "R1", policyRevision: 1, promptRevision: 1, revision: 2 }, key: "DE-6", title: "Labels",
    body: "Text", files: [], messages: [], hasNotes: false, author: "Reviewer", before: ["sensitive"], after: ["copy"], reason: "Only a word",
  };
  let detail: unknown = { reason: "status_rule", change: "move:backlog>planned:open", needs: "ticket.move_plan" };
  const { view, click } = openView(page, { name: page.name, proposal }, () => proposal, () => { throw new ApiError(403, "forbidden", said, detail); });
  await click("Confirm correction");
  expect(view.getByRole("alert")).toHaveTextContent(said);
  detail = { reason: "kind_name" }; // that reason belongs to another refusal
  await click("Confirm correction");
  expect(view.getByRole("alert")).toHaveTextContent("Could not save this change");
  detail = { reason: "else" };
  await click("Confirm correction");
  expect(view.getByRole("alert")).toHaveTextContent("Could not save this change");
});

test("after Intake came back the page says that a choice is waiting, and the same value again is a choice too", async () => {
  const page = { name: "visibility" } as const;
  let current: object = { revision: 2, visibility: "outcome", opened: "7.0", choose: { accepted: 3, comments: 5 } };
  const write = vi.fn(() => { current = { revision: 3, visibility: "outcome", opened: "7.0", choose: null }; return 3; });
  const { view, click } = openView(page, { name: page.name, current }, () => current, write);
  expect(view.getByRole("heading", { name: "Choose what requesters see" })).toBeInTheDocument();
  expect(view.getByText(/^Accepted requests: 3\. Comments written since it closed: 5\./)).toBeInTheDocument();
  expect(view.getByLabelText("What the requester can see")).toHaveValue("outcome");
  await click("Save this choice");
  expect(write).toHaveBeenCalledTimes(1);
  expect(view.queryByText("Choose what requesters see")).toBeNull();
  expect(view.getByText("Save visibility")).toBeDisabled();
});
