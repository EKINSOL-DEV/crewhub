import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, test, vi } from "vitest";
import { intakeClient } from "../api/intake";
import type { IntakeTriageOut } from "../api/types";
import { Closed } from "./Closed";
import { IntakeWaiting } from "./Waiting";

vi.mock("./Directory", async (original) => ({
  ...(await original<object>()),
  useDirectory: () => ({ personId: "jo", projects: [{ slug: "design", name: "Design", waiting: 2 }, { slug: "ops", name: "Ops", waiting: 0 }] }),
}));

function closed(n: number): IntakeTriageOut {
  const requestId = "R" + n;
  return {
    request: { requestId, body: "Text " + n, files: [], reason: "Not now", messages: [], comesFrom: null, resolution: null, ticket: null, gone: { erased: null, files: [], traces: false, failed: null, stays: { text: false, files: 0, name: false } }, view: { version: 1, key: "DE-" + n, title: "Title " + n, revision: 2, outcome: { status: n === 21 ? "withdrawn" : "declined" } } },
    requester: "Morgan", leadState: "closed", erase: null, eraseOnly: false, notes: [], classes: [], refused: [], needsSensitive: [], needsOther: false, kept: {}, nobody: false, nobodyAfter: false, accepted: null, own: false, answer: null, pending: null, proposal: null, answered: false, evidence: [], waitingModeration: [],
    scope: { projectId: "design", requestId, revision: 2, promptRevision: 0, policyRevision: 0 },
  };
}

test("closed requests are read only when asked for, a page at a time, with the reason", async () => {
  const paths: string[] = [];
  const api = intakeClient("design", async <T,>(_: string, path: string) => {
    paths.push(path);
    return (path.includes("before")
      ? { requests: [closed(1)], unreadable: [], damaged: [], next: null }
      : { requests: Array.from({ length: 20 }, (_, i) => closed(21 - i)), unreadable: [], damaged: [], next: "R2" }) as T;
  });
  const view = render(<QueryClientProvider client={new QueryClient()}><Closed api={api} /></QueryClientProvider>);
  expect(paths).toEqual([]);
  await act(async () => { fireEvent.click(view.getByText("Show closed requests")); });
  expect(await view.findByText("Withdrawn")).toBeInTheDocument();
  expect(view.getAllByText(/Not now/)).toHaveLength(20);
  await act(async () => { fireEvent.click(view.getByText("Show older ones")); });
  expect(paths).toEqual(["/api/intake/design/inbox?closed=true", "/api/intake/design/inbox?closed=true&before=R2"]);
  await waitFor(() => expect(view.queryByText("Show older ones")).toBeNull());
});

test("the first page names each project where something waits, and links to it", () => {
  const view = render(<MemoryRouter><IntakeWaiting /></MemoryRouter>);
  expect(view.getAllByRole("link")).toHaveLength(1);
  expect(view.getByText("2 requests wait on you in Intake of Design")).toHaveAttribute("href", "/p/design/intake");
});
