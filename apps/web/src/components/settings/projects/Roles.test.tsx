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
const mira = { id: "mira", displayName: "Mira", kind: "person" as const, restricted: false, disabled: false, yourself: true, owner: false, roles: [{ role: "contributor", source: "standard", byHand: false, counts: true, canBeTaken: false, whyNot: "It follows from the account" }], keptAway: [] as string[], mayBeGiven: ["triager"] };
const contents = {
  inForce: false, closed: null, unknown: [], ruleActions: [], actions: [{ id: "ticket.edit", name: "Edit a ticket" }, { id: "ticket.comment", name: "Write a comment" }],
  roles: [{ id: "reviewer", canChange: true, own: true, actions: ["ticket.edit"], locked: [], standard: ["ticket.comment"], mayContain: [] }],
  transitions: [{ id: "move:planned>review:open", from: "planned", to: "review", effect: "open", standard: "ticket.edit", needs: "none", own: true, canChange: true }],
};
const show = (data: Partial<ProjectRolesResponse>, readOnly = false, noContents = false) => {
  get.mockImplementation((url: string) => url.endsWith("/contents") ? (noContents ? Promise.reject(new ApiError(404, "not_found", "")) : Promise.resolve(contents)) : Promise.resolve({ inForce: false, firstVersion: true, closed: null, accounts: [mira], history: [], ...data }));
  return render(<QueryClientProvider client={new QueryClient()}><Roles slug="design" readOnly={readOnly} /></QueryClientProvider>);
};

it("gives a role only on the preview that was shown", async () => {
  const plan = (hash: string, summary: string) => ({ displayName: "Mira", yourself: true, inForce: false, stays: false, actions: [{ id: "intake.ask", name: summary, summary: `${summary}, once`, more: true, now: "deny", after: "allow" }], gains: ["intake.ask"], loses: [], hash });
  post.mockResolvedValueOnce(plan("h1", "Ask the requester")).mockRejectedValueOnce(new ApiError(409, "stale", "changed")).mockResolvedValueOnce(plan("h2", "Ask and decline")).mockResolvedValueOnce({});
  const view = show({});
  fireEvent.click(await screen.findByRole("button", { name: "Change the roles of Mira" }));
  fireEvent.click(screen.getByRole("menuitem", { name: /Triager/ }));
  expect(await screen.findByText("Ask the requester")).toBeInTheDocument();
  expect(screen.getByText("Ask the requester, once")).toBeInTheDocument();
  expect(screen.getByText(/This is your own account/)).toBeInTheDocument();
  expect(screen.getByText(/counts only once they are on/)).toBeInTheDocument();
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
  show({ inForce: true, closed: "This project has no first version of its roles yet", accounts: [{ ...mira, roles: [], notGiven: [] }], history: [{ revision: 4, kind: "something_new", savedBy: "mira", savedByName: "Mira", savedAt: "2026-12-23T10:00:00Z", note: "Reviewer may plan", changes: [], contents: [] }] });
  expect(await screen.findByText(/no first version of its roles yet/)).toBeInTheDocument();
  expect(screen.getByText(/Mira changed the roles of this project/)).toBeInTheDocument();
  expect(screen.getByText("Reviewer may plan")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Change the roles/ })).toBeNull();
});

it("says in the history whose role changed, and because of what", async () => {
  const change = (role: string, how: "began" | "ended", source = "standard") => ({ principalId: "bob", displayName: "Bob", role, change: how, source });
  const entry = (revision: number, kind: string, ...changes: ReturnType<typeof change>[]) => ({ revision, kind, savedBy: "mira", savedByName: "Mira", savedAt: "2026-12-23T10:00:00Z", note: "", changes, contents: [] });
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

it("says in the history what a role got and lost, and what a move needs, with the reason", async () => {
  const entry = { revision: 6, kind: "definition", savedBy: "mira", savedByName: "Mira", savedAt: "2026-12-23T10:00:00Z", note: "Only designers edit", changes: [] };
  show({ history: [{ ...entry, contents: [{ what: "role", name: "reviewer", before: null, after: ["ticket.edit"] }, { what: "change", name: "move:planned>review:open", before: null, after: ["none"] }] }] });
  expect(await screen.findByText("Mira changed what Reviewer may do. Added: Edit a ticket. Taken out: Write a comment.")).toBeInTheDocument();
  expect(screen.getByText("Mira changed what a move needs: Planned to Review needs Nobody")).toBeInTheDocument();
  expect(screen.getByText("Only designers edit")).toBeInTheDocument();
});

it("says that roles can be prepared only where that is so, and one thing once", async () => {
  const says = async (data: Partial<ProjectRolesResponse>, readOnly: boolean, sentence: string, other: RegExp | null) => {
    const view = show(data, readOnly);
    expect(await screen.findByText(sentence)).toBeInTheDocument();
    if (other) expect(screen.queryByText(other)).toBeNull();
    return view;
  };
  const idle = "The roles do nothing yet: crewhub does not use them to decide who may do what";
  (await says({}, false, `${idle}. You can already prepare them here.`, null)).unmount();
  (await says({ firstVersion: false, closed: "The project has no first version" }, false, `${idle}, and nobody can be given a role in this project yet.`, /prepare them|first version/)).unmount();
  await says({ firstVersion: false, closed: "This project is archived" }, true, `${idle}.`, /prepare them|nobody can be given/);
  expect(screen.getByText("This project is archived.")).toBeInTheDocument();
});

it("before the first version nobody reads that they can change nothing, and no role is counted", async () => {
  const bob = { ...mira, id: "bob", displayName: "Bob", yourself: false, roles: [], notGiven: [] };
  const view = show({ firstVersion: false, closed: "This project has no first version of its roles yet", accounts: [bob] });
  expect(await screen.findByTestId("role-row-bob")).toBeInTheDocument();
  await screen.findByTestId("contents-reviewer");
  expect(screen.queryByText(/change nothing in it/)).toBeNull();
  expect(screen.queryByText("Nobody here")).toBeNull();
  view.unmount();
  show({ accounts: [bob, { ...bob, id: "old", displayName: "Old", disabled: true }] });
  expect(await screen.findByTestId("role-row-old")).not.toHaveTextContent(/change nothing in it/); /* off: can do nothing at all */
  expect(screen.getByTestId("role-row-bob")).toHaveTextContent(/change nothing in it/);
  expect(await screen.findByText("Nobody here")).toBeInTheDocument();
});

it("a role that only opens a move says which one, never that nothing changes", async () => {
  post.mockResolvedValueOnce({ displayName: "Mira", yourself: false, inForce: false, stays: false, actions: [], gains: ["move:planned>review:open", "intake:admit_planned"], loses: [], hash: "h1",
    transitions: [{ id: "move:planned>review:open", now: "deny", after: "allow" }, { id: "intake:admit_planned", now: "deny", after: "conditional" }] });
  show({});
  await screen.findByTestId("contents-reviewer");
  fireEvent.click(screen.getByRole("button", { name: "Change the roles of Mira" }));
  fireEvent.click(screen.getByRole("menuitem", { name: /Triager/ }));
  const dialog = await screen.findByTestId("role-dialog");
  await waitFor(() => expect(dialog).toHaveTextContent("Move a ticket: Planned to Review"));
  expect(dialog).toHaveTextContent("Accept a request into Planned");
  expect(dialog).not.toHaveTextContent(/nothing changes|changes nothing/i);
});

it("does not say that the roles do nothing when it cannot be read whether they are on", async () => {
  post.mockResolvedValueOnce({ displayName: "Mira", yourself: false, inForce: null, stays: false, actions: [], gains: [], loses: [], hash: "h1" });
  show({ inForce: null, accounts: [{ ...mira, roles: [], notGiven: [] }] });
  expect(await screen.findByText("crewhub cannot read whether the project roles are on.")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Change the roles of Mira" }));
  fireEvent.click(screen.getByRole("menuitem", { name: /Triager/ }));
  await waitFor(() => expect(screen.getAllByText("crewhub cannot read whether the project roles are on.")).toHaveLength(2));
  expect(screen.getByTestId("project-roles")).not.toHaveTextContent(/do nothing yet|Notices nothing yet/);
  expect(screen.getByTestId("role-dialog")).not.toHaveTextContent(/do nothing yet/);
});

it("without the contents of the roles it shows no internal name", async () => {
  const entry = { revision: 6, kind: "definition", savedBy: "mira", savedByName: "Mira", savedAt: "2026-12-23T10:00:00Z", note: "", changes: [] };
  show({ history: [{ ...entry, contents: [{ what: "role", name: "reviewer", before: [], after: ["ticket.edit", "ticket.close"] }, { what: "change", name: "move:planned>review:open", before: null, after: ["ticket.close"] }] }] }, false, true);
  expect(await screen.findByText("Mira changed what Reviewer may do. Added: a right whose name could not be loaded.")).toBeInTheDocument();
  expect(screen.getByText("Mira changed what a move needs: Planned to Review needs a right whose name could not be loaded")).toBeInTheDocument();
  expect(screen.queryByText(/ticket\.|move:/)).toBeNull();
});

it("names the roles that somebody took away, only there and only where they can be given again", async () => {
  const accounts = [{ ...mira, notGiven: [] }, { ...mira, id: "bob", displayName: "Bob", yourself: false, roles: [], keptAway: ["contributor", "planner"], mayBeGiven: ["contributor", "planner"] }] as ProjectRolesResponse["accounts"];
  const view = show({ accounts });
  expect(await screen.findByTestId("role-row-bob")).toHaveTextContent("Does not come back by itself: Contributor, Planner. Somebody took this away here. You can give it again.");
  expect(screen.getByTestId("role-row-mira")).not.toHaveTextContent(/come back/);
  view.unmount();
  show({ accounts, closed: "This project is archived" }, true);
  expect(await screen.findByTestId("role-row-bob")).not.toHaveTextContent(/come back|again/);
});

it("takes away what a person has from their account, and says beside it what stays", async () => {
  post.mockResolvedValue({ displayName: "Bob", yourself: false, inForce: true, stays: false, actions: [], gains: [], loses: [], hash: "h1" });
  const from = (role: string, source: string, canBeTaken: boolean) => ({ role, source, byHand: source === "admin", counts: true, canBeTaken, whyNot: canBeTaken ? null : "It follows from its place" });
  const accounts = [
    { ...mira, id: "bob", displayName: "Bob", yourself: false, roles: [from("contributor", "standard", true), from("planner", "standard", true), from("reviewer", "standard", true), from("reviewer", "admin", true)], mayBeGiven: [], notGiven: [] },
    { ...mira, id: "ink", displayName: "Ink", kind: "agent", yourself: false, roles: [from("contributor", "legacy", false)], mayBeGiven: [], notGiven: [] },
  ] as ProjectRolesResponse["accounts"];
  show({ inForce: true, accounts });
  const open = async (role: RegExp) => {
    fireEvent.click(await screen.findByRole("button", { name: "Change the roles of Bob" }));
    fireEvent.click(screen.getByRole("menuitem", { name: role })); /* one line, also from two sources */
    const dialog = await screen.findByTestId("role-dialog");
    await waitFor(() => expect(dialog).toHaveTextContent("This counts only in this project, and it stays so until somebody gives Bob the role again. A new project gives Bob the standard roles again."));
    expect(dialog).toHaveTextContent("Work that is open stays with Bob: a ticket that is assigned to them or waits for them stays so.");
    return dialog;
  };
  expect(await open(/Reviewer/)).not.toHaveTextContent("Planner contains");
  fireEvent.click(screen.getByText("Cancel"));
  await waitFor(() => expect(screen.queryByTestId("role-dialog")).toBeNull());
  expect(await open(/Contributor/)).toHaveTextContent("Bob also has the role Planner. By the standard, Planner contains everything that Contributor gives");
  expect(screen.queryByRole("button", { name: "Change the roles of Ink" })).toBeNull(); /* an agent keeps what follows from its place */
});

it("says that agents from outside are shut out at once, only when the server says so", async () => {
  const bob = [{ ...mira, id: "bob", displayName: "Bob", yourself: false, roles: [{ ...mira.roles[0], role: "planner", canBeTaken: true, whyNot: null }], mayBeGiven: [], notGiven: [] }] as ProjectRolesResponse["accounts"];
  const plan = { displayName: "Bob", yourself: false, inForce: false, stays: false, actions: [], gains: [], loses: [], hash: "h1" };
  const opened = async (more: object) => {
    post.mockResolvedValueOnce({ ...plan, agentsAsked: null, ...more });
    const view = show({ accounts: bob });
    fireEvent.click(await screen.findByRole("button", { name: "Change the roles of Bob" }));
    fireEvent.click(screen.getByRole("menuitem", { name: /Planner/ }));
    const dialog = await screen.findByTestId("role-dialog");
    await waitFor(() => expect(dialog).toHaveTextContent("Work that is open stays with Bob"));
    const text = dialog.textContent;
    view.unmount();
    return text;
  };
  const out = "Agents from outside this project can no longer do what Bob asked them to do here. While the agent write boundary is on, that counts at once";
  const off = await opened({ agentsAsked: "shut_out" });
  expect(off).toContain(out);
  expect(off).toContain("For Bob this change counts only once they are on.");
  const on = await opened({ agentsAsked: "shut_out", inForce: true });
  expect(on).toContain(out);
  expect(on).not.toContain("do nothing yet");
  const other = await opened({});
  expect(other).not.toContain("Agents from outside");
  expect(other).toContain("This change counts only once they are on.");
});
