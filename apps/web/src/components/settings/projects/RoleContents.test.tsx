/* What a role may do changes only after its comparison, with a reason; what nobody can do any more needs a yes of its own, and that yes belongs to the list that was shown. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const get = vi.fn();
const post = vi.fn();
vi.mock("../../../api/client", async (orig) => ({ ...((await orig()) as object), api: { get: (url: string) => get(url), post: (url: string, body: unknown) => post(url, body) } }));
vi.mock("../../Toast", () => ({ useToast: () => ({ toast: vi.fn() }) }));

import { ApiError } from "../../../api/client";
import type { RoleAccount, RoleContentsResponse } from "../../../api/types";
import { RoleContents } from "./RoleContents";

afterEach(() => { cleanup(); post.mockReset(); });
const actions = [["edit", "Edit a ticket"], ["plan", "Plan a ticket"], ["note", "Write a comment"]].map(([id, name]) => ({ id, name, summary: `${name} (all of it)`, more: id === "edit" }));
const role = (id: string, has: string[], more = {}) => ({ id, summary: "", canChange: true, own: false, actions: has, locked: [], standard: has, mayContain: ["edit", "plan", "note"], ...more });
const holds = (id: string, kind: RoleAccount["kind"], ...roles: string[]) => ({ id, kind, roles: roles.map((name) => ({ role: name, counts: true })) }) as unknown as RoleAccount;
const show = (data: Partial<RoleContentsResponse> = {}, accounts?: RoleAccount[]) => {
  get.mockResolvedValue({ projectId: "p", slug: "design", state: "seeded", inForce: false, contentsRevision: 4, closed: null, actions, unknown: [], ruleActions: ["edit", "plan"], roles: [role("contributor", ["edit", "note"]), role("planner", ["edit", "note", "plan"])],
    transitions: [{ id: "move:planned>review:open", from: "planned", to: "review", effect: "open", standard: "edit", needs: "edit", own: false, canChange: true }], ...data });
  render(<QueryClientProvider client={new QueryClient()}><RoleContents slug="design" accounts={accounts} /></QueryClientProvider>);
};
const plan = (hash: string, more = {}) => ({ inForce: false, accounts: [], unchanged: 3, nobody: { actions: [], transitions: [] }, stillHappens: [], warning: null, hash, ...more });
const dialog = () => within(screen.getByTestId("contents-dialog"));
const save = () => dialog().getByText<HTMLButtonElement>("Save");

it("says that a change here is saved only where it can be", async () => {
  show();
  expect(await screen.findByText(/a change here is saved/)).toBeInTheDocument();
  cleanup();
  show({ closed: "This project is archived" });
  expect(await screen.findByText("The roles do nothing yet, and nothing can be changed here now.")).toBeInTheDocument();
  expect(screen.getByText("This project is archived.")).toBeInTheDocument();
  expect(screen.queryByText(/a change here is saved/)).toBeNull();
});

it("saves a role with a reason on the comparison that was shown, and the planner along with the contributor", async () => {
  const bob = { id: "bob", displayName: "Bob", kind: "person", disabled: false, yourself: false, actions: [{ id: "edit", now: "allow", after: "deny" }], transitions: [{ id: "intake:admit_planned", now: "allow", after: "deny" }], gains: [], loses: ["edit", "intake:admit_planned"] };
  post.mockResolvedValueOnce(plan("h1", { accounts: [bob], nobody: { actions: ["edit"], transitions: ["create:done"] } })).mockRejectedValueOnce(new ApiError(409, "stale", "changed"))
    .mockResolvedValueOnce(plan("h2", { nobody: { actions: ["edit"], transitions: [] } })).mockResolvedValueOnce({});
  show();
  const card = within(await screen.findByTestId("contents-contributor"));
  expect(card.getByText("Edit a ticket (all of it)")).toBeInTheDocument(); /* says more */
  expect(card.queryByText("Write a comment (all of it)")).toBeNull();
  fireEvent.click(card.getByLabelText("Edit a ticket"));
  fireEvent.click(card.getByText("See who gains or loses"));
  expect(await dialog().findByText("Bob")).toBeInTheDocument();
  expect(dialog().getByText("Accept a request into Planned")).toBeInTheDocument();
  expect(dialog().getByText("Make a ticket directly in Done")).toBeInTheDocument();
  fireEvent.change(dialog().getByLabelText("Why do you change this?"), { target: { value: "Only designers" } });
  expect(save().disabled).toBe(true);
  fireEvent.click(dialog().getByLabelText("Yes, nobody needs to do this here"));
  fireEvent.click(save());
  expect(await dialog().findByRole("alert")).toHaveTextContent("Something changed since this was checked");
  await dialog().findByLabelText("Yes, nobody needs to do this here");
  expect(save().disabled).toBe(true); /* the yes was for the earlier list */
  fireEvent.click(dialog().getByLabelText("Yes, nobody needs to do this here"));
  fireEvent.click(save());
  await waitFor(() => expect(screen.queryByTestId("contents-dialog")).toBeNull());
  expect(post.mock.calls[3]).toEqual(["/api/projects/design/access/contents", { roles: { contributor: ["note"], planner: ["note", "plan"] }, hash: "h2", reason: "Only designers", acceptNobody: true, contentsRevision: 4 }]);
});

it("a right that is added goes to the contributor alone unless the admin says both, and a role that nobody has says so", async () => {
  post.mockResolvedValue(plan("h1"));
  show({ roles: [role("contributor", ["edit"]), role("planner", ["edit"])] }, [holds("bob", "person", "planner"), holds("bot", "agent", "planner"), holds("al", "admin")]);
  expect(await screen.findByText("1 person, 1 agent")).toBeInTheDocument();
  const card = within(screen.getByTestId("contents-contributor"));
  expect(card.getByText("Nobody here")).toBeInTheDocument();
  fireEvent.click(card.getByLabelText("Write a comment"));
  expect(card.getByLabelText<HTMLInputElement>("Change the role Planner in the same way").checked).toBe(false);
  fireEvent.click(card.getByText("See who gains or loses"));
  expect(await dialog().findByText("Nobody here has this role yet, so nobody gains or loses anything.")).toBeInTheDocument();
  expect(dialog().getByText("Change what Contributor may do")).toBeInTheDocument();
  expect(post.mock.calls[0][1].roles).toEqual({ contributor: ["edit", "note"] });
  fireEvent.click(dialog().getByText("Cancel"));
  fireEvent.click(card.getByLabelText("Write a comment"));
  fireEvent.click(card.getByLabelText("Edit a ticket"));
  expect(card.getByLabelText<HTMLInputElement>("Change the role Planner in the same way").checked).toBe(true); /* taken away: from both */
  fireEvent.click(card.getByLabelText("Write a comment"));
  expect(card.getByLabelText<HTMLInputElement>("Change the role Planner in the same way").checked).toBe(false); /* added and taken away in one go: this role alone */
  fireEvent.click(card.getByLabelText("Write a comment"));
  fireEvent.click(card.getByText("See who gains or loses"));
  expect(await dialog().findByText("Change what Contributor and Planner may do")).toBeInTheDocument();
});

it("in a closed project a role still goes back to the standard, and the page says when it cannot show for whom", async () => {
  post.mockResolvedValueOnce(plan("h1", { accounts: null, unchanged: null, warning: "The sentence of the server" }));
  show({ closed: "This project is archived", roles: [role("reviewer", ["note"], { own: true, standard: ["edit", "note"] })] });
  const card = within(await screen.findByTestId("contents-reviewer"));
  expect(card.queryByRole("checkbox")).toBeNull();
  expect(card.queryByText("See who gains or loses")).toBeNull();
  fireEvent.click(card.getByText("Back to the standard"));
  expect(await dialog().findByText("The sentence of the server")).toBeInTheDocument();
  expect(post.mock.calls[0][1]).toEqual({ roles: { reviewer: null }, contentsRevision: 4 });
});

it("sends the whole table of moves, and names what this version does not know", async () => {
  post.mockResolvedValue(plan("h1", { stillHappens: [{ change: "move:planned>review:open", what: "release_published" }] }));
  show({ unknown: [{ what: "role", name: "painter", within: null }] });
  expect(await screen.findByText(/The role painter\./)).toBeInTheDocument();
  const card = within(screen.getByTestId("contents-status"));
  fireEvent.change(card.getByLabelText("What this move needs: Planned to Review"), { target: { value: "none" } });
  fireEvent.click(card.getByText("See who gains or loses"));
  expect(await dialog().findByText("Planned to Review: when somebody publishes a release")).toBeInTheDocument();
  expect(post.mock.calls[0][1]).toEqual({ rules: { "move:planned>review:open": "none" }, contentsRevision: 4 });
});

it("does not undo what somebody else saved after this page was read, and shows how it is now", async () => {
  const changed = new ApiError(409, "stale", "changed", { reason: "contents_changed" });
  post.mockResolvedValueOnce(plan("h1")).mockRejectedValueOnce(changed);
  show();
  const card = within(await screen.findByTestId("contents-planner"));
  fireEvent.click(card.getByLabelText("Edit a ticket"));
  get.mockResolvedValue({ ...(await get.mock.results.at(-1)!.value), contentsRevision: 5, roles: [role("planner", ["edit", "plan"], { own: true, standard: ["edit", "note", "plan"] })] });
  fireEvent.click(card.getByText("See who gains or loses"));
  fireEvent.change(await dialog().findByLabelText("Why do you change this?"), { target: { value: "Mine" } });
  fireEvent.click(save());
  expect(await dialog().findByRole("alert")).toHaveTextContent("Somebody else changed this in the meantime");
  expect(dialog().queryByText("Save")).toBeNull();
  expect(post).toHaveBeenCalledTimes(2); /* not compared again: the same old choice would be refused again */
  fireEvent.click(dialog().getByText("Close"));
  await waitFor(() => expect(within(screen.getByTestId("contents-planner")).getByLabelText<HTMLInputElement>("Write a comment").checked).toBe(false));
});

it("a choice is gone after it was saved: back to the standard does not bring the old ticks back", async () => {
  post.mockResolvedValue(plan("h1"));
  const standard = [role("reviewer", ["edit"], { standard: ["edit"], mayContain: ["edit", "note"] })];
  show({ roles: standard });
  const note = () => within(screen.getByTestId("contents-reviewer")).getByLabelText<HTMLInputElement>("Write a comment");
  await screen.findByTestId("contents-reviewer");
  const first = await get.mock.results.at(-1)!.value;
  const saveAs = async (button: string, contentsRevision: number, roles: unknown[], ticked: boolean) => {
    get.mockResolvedValue({ ...first, contentsRevision, roles });
    fireEvent.click(within(screen.getByTestId("contents-reviewer")).getByText(button));
    fireEvent.change(await dialog().findByLabelText("Why do you change this?"), { target: { value: "Mine" } });
    fireEvent.click(save());
    await waitFor(() => expect(screen.queryByTestId("contents-dialog")).toBeNull());
    await waitFor(() => expect(within(screen.getByTestId("contents-reviewer")).queryByText("Changed here") !== null).toBe(ticked));
  };
  fireEvent.click(note());
  await saveAs("See who gains or loses", 5, [role("reviewer", ["edit", "note"], { own: true, standard: ["edit"], mayContain: ["edit", "note"] })], true);
  expect(note().checked).toBe(true);
  await saveAs("Back to the standard", 6, standard, false);
  expect(note().checked).toBe(false);
  expect(screen.queryByText("Undo my choices")).toBeNull();
});

it("does not say that the roles do nothing when it cannot be read whether they are on", async () => {
  show({ inForce: null });
  expect(await screen.findByText("crewhub cannot read whether the project roles are on.")).toBeInTheDocument();
  expect(screen.queryByText(/do nothing yet/)).toBeNull();
});

const READY = "This right is about the button. Anyone who may change a ticket's labels can also set this label or take it away, and anyone who may make a ticket can give it this label from the start.";
const TRIAGER = "A triager can correct the title and the description of an accepted ticket through the roles Contributor and Planner, which every ordinary person has.";
const OUT = "After this, neither Contributor nor Planner allows changing the title and the description. Triagers can then no longer correct an accepted ticket, unless they are an admin.";
const TEXT = "ticket.edit_text";
const named = [[TEXT, "Change the text"], ["note", "Write a comment"], ["ticket.mark_ready", "Mark as ready"]].map(([id, name]) => ({ id, name, summary: name, more: false }));
const may = { mayContain: [TEXT, "note"] };
const team = (contributor: string[], planner: string[]) => ({ actions: named, roles: [role("contributor", contributor, { ...may, standard: [TEXT, "note"] }), role("planner", planner, may), role("reviewer", [], { locked: ["ticket.mark_ready"] }), role("triager", [], { canChange: false })] });

it("says beside the button for ready that the label has other ways, and beside Triager where the correcting comes from", async () => {
  show(team([TEXT, "note"], [TEXT]));
  expect(within(await screen.findByTestId("contents-reviewer")).getByText(READY)).toBeInTheDocument();
  expect(screen.getAllByText(READY)).toHaveLength(1);
  expect(within(screen.getByTestId("contents-triager")).getByText(TRIAGER)).toBeInTheDocument();
  expect(screen.getAllByText(TRIAGER)).toHaveLength(1);
  cleanup();
  show(team(["note"], ["note"])); /* here it would not be true */
  await screen.findByTestId("contents-triager");
  expect(screen.queryByText(TRIAGER)).toBeNull();
});

it.each([
  ["taken from both", [TEXT, "note"], [TEXT, "note"], "contributor", "Change the text", true, true],
  ["taken from one, the planner keeps it", [TEXT, "note"], [TEXT, "note"], "contributor", "Change the text", false, false],
  ["taken from the last one", ["note"], [TEXT, "note"], "planner", "Change the text", null, true],
  ["given back to one", ["note"], ["note"], "contributor", "Change the text", null, false],
  ["something else, and it stays in neither", ["note"], ["note"], "planner", "Write a comment", null, true],
  ["something else, and it stays in both", [TEXT, "note"], [TEXT, "note"], "planner", "Write a comment", null, false],
])("before saving it says that triagers cannot correct any more, only when neither role has it: %s", async (_, contributor, planner, which, what, both, warns) => {
  post.mockResolvedValue(plan("h1"));
  show(team(contributor, planner));
  const card = within(await screen.findByTestId(`contents-${which}`));
  fireEvent.click(card.getByLabelText(what));
  if (both !== null) {
    const along = card.getByLabelText<HTMLInputElement>("Change the role Planner in the same way");
    if (along.checked !== both) fireEvent.click(along);
  }
  fireEvent.click(card.getByText("See who gains or loses"));
  await dialog().findByLabelText("Why do you change this?");
  expect(dialog().queryAllByText(OUT)).toHaveLength(warns ? 1 : 0);
});

it("back to the standard gives the correcting back, so nothing is said", async () => {
  post.mockResolvedValue(plan("h1"));
  const data = team(["note"], ["note"]);
  data.roles[0].own = true;
  show(data);
  fireEvent.click(within(await screen.findByTestId("contents-contributor")).getByText("Back to the standard"));
  await dialog().findByLabelText("Why do you change this?");
  expect(dialog().queryByText(OUT)).toBeNull();
});

const LETS = "This also lets them make a ticket in Backlog for that milestone.", MAKES = "This also makes the ticket of the release itself.";
it("says beside a right what it brings along, and only there", async () => {
  const rights = [["milestone.members", "Members"], ["release.draft", "Draft"], ["note", "Write a comment"]].map(([id, name]) => ({ id, name, summary: name, more: false }));
  show({ actions: rights, roles: [role("contributor", rights.map((a) => a.id), { mayContain: rights.map((a) => a.id) })] });
  const card = within(await screen.findByTestId("contents-contributor"));
  expect(card.getByLabelText("Members")).toHaveAccessibleDescription(LETS);
  expect(card.getByLabelText("Draft")).toHaveAccessibleDescription(MAKES);
  expect(screen.getAllByText(LETS)).toHaveLength(1);
  expect(screen.getAllByText(MAKES)).toHaveLength(1);
});

it("the keyboard goes from the tick that was changed straight to the button", async () => {
  show();
  const card = within(await screen.findByTestId("contents-contributor"));
  const skips = () => card.getAllByRole("button", { name: "Go to the buttons under this list" });
  expect(skips()).toHaveLength(1); /* before the list */
  const tick = card.getByLabelText("Edit a ticket");
  fireEvent.click(tick);
  const [, after] = skips();
  expect(tick.compareDocumentPosition(after) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(after.compareDocumentPosition(card.getByLabelText("Write a comment")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(after);
  expect(card.getByText("See who gains or loses")).toHaveFocus();
});
