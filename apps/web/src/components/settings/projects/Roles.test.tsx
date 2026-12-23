/* A role changes only after its preview, with the hash of what was shown; when something changed meanwhile it is previewed again and the person presses again. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const get = vi.fn();
const post = vi.fn();
vi.mock("../../../api/client", async (orig) => ({ ...((await orig()) as object), api: { get: (url: string) => get(url), post: (url: string, body: unknown) => post(url, body) } }));
vi.mock("../../Toast", () => ({ useToast: () => ({ toast: vi.fn() }) }));

import { ApiError } from "../../../api/client";
import type { ProjectRolesResponse } from "../../../api/types";
import { Roles } from "./Roles";

afterEach(() => { cleanup(); post.mockReset(); });
const mira = { id: "mira", displayName: "Mira", kind: "person" as const, restricted: false, disabled: false, yourself: true, owner: false, roles: [{ role: "contributor", source: "standard", byHand: false, counts: true, canBeTaken: false, whyNot: "It follows from the account" }], mayBeGiven: ["triager"] };
const show = (data: Partial<ProjectRolesResponse>, readOnly = false) => {
  get.mockImplementation(async () => ({ inForce: false, firstVersion: true, closed: null, accounts: [mira], history: [], ...data }));
  return render(<QueryClientProvider client={new QueryClient()}><Roles slug="design" readOnly={readOnly} /></QueryClientProvider>);
};

it("gives a role only on the preview that was shown", async () => {
  const plan = (hash: string, summary: string) => ({ displayName: "Mira", yourself: true, inForce: false, stays: false, actions: [{ id: "intake.ask", summary, now: "deny", after: "allow" }], gains: ["intake.ask"], loses: [], hash });
  post.mockResolvedValueOnce(plan("h1", "Ask the requester")).mockRejectedValueOnce(new ApiError(409, "stale", "changed")).mockResolvedValueOnce(plan("h2", "Ask and decline")).mockResolvedValueOnce({});
  const view = show({});
  fireEvent.click(await screen.findByRole("button", { name: "Change the roles of Mira" }));
  fireEvent.click(screen.getByRole("menuitem", { name: /Triager/ }));
  expect(await screen.findByText("Ask the requester")).toBeInTheDocument();
  expect(screen.getByText(/This is your own account/)).toBeInTheDocument();
  expect(screen.getByText(/counts only once they are active/)).toBeInTheDocument();
  fireEvent.click(screen.getByText("Give the role"));
  expect(await screen.findByText("Ask and decline")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("Something changed since this was checked");
  expect(post).toHaveBeenCalledTimes(3); /* the person presses again, not the dialog */
  fireEvent.click(screen.getByText("Give the role"));
  await waitFor(() => expect(screen.queryByTestId("role-dialog")).toBeNull());
  expect(post.mock.calls.filter(([url]) => url === "/api/projects/design/access/mira/roles").map(([, body]) => body.hash)).toEqual(["h1", "h2"]);
  view.unmount();
});

it("gives no role in a closed project, says why, and shows an entry of an unknown kind by who, when and its note", async () => {
  show({ closed: "This project has no first version of its roles yet", history: [{ revision: 4, kind: "definition", savedBy: "mira", savedByName: "Mira", savedAt: "2026-12-23T10:00:00Z", note: "Reviewer may plan", changes: [] }] });
  expect(await screen.findByText(/no first version of its roles yet/)).toBeInTheDocument();
  expect(screen.getByText(/Mira changed the roles of this project/)).toBeInTheDocument();
  expect(screen.getByText("Reviewer may plan")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Change the roles/ })).toBeNull();
});

it("says in the history whose role changed, and because of what", async () => {
  const change = (role: string, how: "began" | "ended", source = "standard") => ({ principalId: "bob", displayName: "Bob", role, change: how, source });
  const entry = (revision: number, kind: string, ...changes: ReturnType<typeof change>[]) => ({ revision, kind, savedBy: "mira", savedByName: "Mira", savedAt: "2026-12-23T10:00:00Z", note: "", changes });
  show({ history: [entry(5, "compat", change("lead_agent", "ended")), entry(4, "conversion", change("planner", "began", "conversion")), entry(3, "save", change("triager", "ended", "admin"), change("triager", "ended", "conversion"))] as ProjectRolesResponse["history"] });
  expect(await screen.findByText(/The role Lead agent of Bob ended, because an account, its projects or the lead changed/)).toBeInTheDocument();
  expect(screen.getByText(/Mira gave Bob the role Planner/)).toBeInTheDocument();
  expect(screen.getAllByText(/Mira took the role Triager away from Bob/)).toHaveLength(1);
  expect(screen.queryByText(/changed the roles of this project/)).toBeNull();
});

it("in an archived project a role can still be taken away, and none given; a lost answer is not called a failure", async () => {
  post.mockResolvedValueOnce({ displayName: "Mira", yourself: false, inForce: true, stays: false, actions: [], gains: [], loses: [], hash: "h1" }).mockRejectedValueOnce(new ApiError(0, "network", ""));
  show({ closed: "This project is archived", accounts: [{ ...mira, yourself: false, roles: [{ role: "triager", source: "admin", byHand: true, counts: true, canBeTaken: true, whyNot: null }], mayBeGiven: ["planner"] }] as ProjectRolesResponse["accounts"] }, true);
  fireEvent.click(await screen.findByRole("button", { name: "Change the roles of Mira" }));
  expect(screen.queryByRole("menuitem", { name: /Planner/ })).toBeNull();
  fireEvent.click(screen.getByRole("menuitem", { name: /Triager/ }));
  await waitFor(() => expect(screen.getByText<HTMLButtonElement>("Take it away").disabled).toBe(false));
  fireEvent.click(screen.getByText("Take it away"));
  expect(await screen.findByRole("alert")).toHaveTextContent("It is not sure whether this was done. Close this and look at the list.");
});
