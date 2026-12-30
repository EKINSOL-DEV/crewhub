/* The owner puts the project roles on Log, and from there turns them on. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { RolesMissing, RolesReady } from "../../api/rolesSwitch";
import { RolesOn } from "./RolesOn";

const get = vi.fn<(path: string) => Promise<unknown>>();
const post = vi.fn<(path: string, body: unknown) => Promise<unknown>>();
vi.mock("../../api/client", async (orig) => ({ ...((await orig()) as object), api: { get: (path: string) => get(path), post: (path: string, body: unknown) => post(path, body) } }));
const toast = vi.fn();
vi.mock("../Toast", () => ({ useToast: () => ({ toast }) }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

const line = (id: string, holds: "log" | "on", people = false): RolesMissing => ({ id, holds, people, sentence: `Sentence of ${id}.` });

function open(position: RolesReady["position"], missing: RolesMissing[] = [], revision: number | null = 4) {
  const now: { said: RolesReady } = { said: { position, revision, missing } };
  get.mockImplementation(async () => now.said);
  render(<QueryClientProvider client={new QueryClient()}><RolesOn /></QueryClientProvider>);
  return now;
}
const button = (name: string) => screen.getByRole("button", { name, hidden: true });
const confirm = (name: string) => screen.getAllByRole("button", { name, hidden: true }).at(-1)!;

it.each<[string, RolesReady["position"], RolesMissing[]]>([
  ["the switch cannot be read", null, [line("switch", "log")]],
  ["Log waits for something the owner cannot do", "off", [line("filled", "log"), line("counts", "log", true)]],
])("shows nothing while %s", async (_, position, missing) => {
  open(position, missing);
  await waitFor(() => expect(get).toHaveBeenCalledWith("/api/access/state?missing=true"));
  await new Promise((done) => setTimeout(done));
  expect(screen.queryByTestId("roles-on")).toBeNull();
});

it("while they are off it names only what holds back Log, and gives no button", async () => {
  open("off", [line("filled", "log"), line("boundary", "on"), line("owner", "on", true)]);
  expect(await screen.findByTestId("roles-on")).toHaveTextContent("This is not possible yet. Still missing:");
  expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Sentence of filled."]);
  expect(screen.queryByRole("button")).toBeNull();
});

it.each<[RolesReady["position"], number]>([["off", 1], ["log", 0], ["on", 0]])("says only while they are off that a new installation starts with them on (%s)", async (position, n) => {
  open(position);
  await screen.findByTestId("roles-on");
  expect(screen.queryAllByText(/New installations of crewhub start with the project roles on\. Here they are off/)).toHaveLength(n);
});

it("on Log it names all that On still needs", async () => {
  open("log", [line("filled", "log"), line("boundary", "on"), line("owner", "on", true)]);
  await screen.findByTestId("roles-on");
  expect(screen.getAllByRole("listitem", { hidden: true })).toHaveLength(3);
  expect(screen.queryByRole("button")).toBeNull();
});

it.each([[1, "And 1 more thing that people still have to finish."], [3, "And 3 more things that people still have to finish."]])("folds in what waits for people, %s of them, under what the server sees", async (n, words) => {
  open("log", [...Array.from({ length: n }, (_, i) => line(`people${i}`, "on", true)), line("boundary", "on")]);
  const fold = (await screen.findByText(words)).closest("details")!;
  expect(fold.open).toBe(false);
  expect(fold.querySelectorAll("li")).toHaveLength(n);
  const all = screen.getAllByRole("listitem", { hidden: true });
  expect(all).toHaveLength(n + 1);
  expect(all[0]).toHaveTextContent("Sentence of boundary.");
  expect(fold.contains(all[0]!)).toBe(false);
});

it("folds nothing in when only people are left", async () => {
  open("log", [line("review", "on", true), line("owner", "on", true)]);
  await screen.findByTestId("roles-on");
  expect(screen.getAllByRole("listitem")).toHaveLength(2);
  expect(document.querySelector("details")).toBeNull();
});

it("puts them on Log after the second click, and then shows the step to On", async () => {
  const now = open("off", [line("boundary", "on")]);
  await screen.findByTestId("roles-on");
  fireEvent.click(button("Put them on Log"));
  expect(screen.getByText("Nothing is refused by this. You can turn it off again at any moment.")).toBeInTheDocument();
  expect(screen.queryByText(/an agent from outside/)).toBeNull();
  expect(post).not.toHaveBeenCalled();
  post.mockImplementation(async () => { now.said = { position: "log", revision: 5, missing: [line("boundary", "on")] }; return { position: "log", revision: 5 }; });
  fireEvent.click(confirm("Put them on Log"));
  expect(await screen.findByText("Turn the project roles on")).toBeInTheDocument();
  expect(post.mock.calls).toEqual([["/api/project-access/enforcing", { to: "log", revision: 4 }]]);
  expect(toast).toHaveBeenCalledWith("The project roles are on Log.");
});

it("says what On changes before the click, turns them on, and then shows the way back", async () => {
  const now = open("log");
  await screen.findByTestId("roles-on");
  fireEvent.click(button("Turn the roles on"));
  expect(screen.getByText(/From then on crewhub refuses what the roles do not allow/)).toBeInTheDocument();
  expect(screen.getByText(/an agent from outside a project can only work on a ticket where somebody let it in/)).toBeInTheDocument();
  post.mockImplementation(async () => { now.said = { position: "on", revision: 5, missing: [] }; return { position: "on", revision: 5 }; });
  fireEvent.click(confirm("Turn the roles on"));
  expect(await screen.findByText("Put the project roles back on Log")).toBeInTheDocument();
  expect(post.mock.calls).toEqual([["/api/project-access/enforcing", { to: "on", revision: 4 }]]);
  expect(toast).toHaveBeenCalledWith("The project roles are on.");
});

it.each([
  ["on", "that is On: it keeps refusing."],
  ["log", "that is Log: it writes down what it would refuse, and refuses nothing."],
  [undefined, "then counts as its own setting stands."],
])("puts them back on Log after the second click, and says what the write boundary (%s) then does", async (boundary, says) => {
  const now = open("on", [line("boundary", "on")]);
  await screen.findByTestId("roles-on");
  expect(button("Put them back on Log")).not.toHaveClass("btn-primary"); // a way back, not the next step
  expect(screen.queryByRole("listitem")).toBeNull(); // what holds back only On is not asked for the way back
  get.mockImplementation(async (path) => path.includes("agent_write_boundary") ? { feature: { key: "agent_write_boundary", value: boundary } } : now.said);
  fireEvent.click(button("Put them back on Log"));
  expect(screen.getByText(/the project roles refuse nobody anything/)).toBeInTheDocument();
  expect(screen.getByText(/^Where Intake is on, its pages close/)).toBeInTheDocument();
  expect(screen.getByText("Where the owner allowed a plugin to refuse changes, that stops too, until the project roles are on again.")).toBeInTheDocument();
  expect(await screen.findByText(new RegExp(says.replace(/[.]/g, "\\.")))).toBeInTheDocument();
  expect(post).not.toHaveBeenCalled();
  post.mockImplementation(async () => { now.said = { position: "log", revision: 5, missing: [] }; return { position: "log", revision: 5 }; });
  fireEvent.click(confirm("Put them back on Log"));
  expect(await screen.findByText("Turn the project roles on")).toBeInTheDocument();
  expect(post.mock.calls).toEqual([["/api/project-access/enforcing", { to: "log", revision: 4 }]]);
  expect(toast).toHaveBeenCalledWith("The project roles are on Log.");
});

it("gives no way back while something is missing that Log asks, and names it", async () => {
  open("on", [line("migration", "log"), line("boundary", "on")]);
  await screen.findByTestId("roles-on");
  expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Sentence of migration."]);
  expect(screen.queryByRole("button")).toBeNull();
});

it.each([
  [new ApiError(409, "version_conflict", "x"), "Something changed since you looked, so nothing was saved."],
  [new ApiError(409, "conflict", "x"), "Something changed since you looked, so nothing was saved."],
  [new ApiError(403, "owner_only", "Only the owner may do this."), "Only the owner may do this."],
  [new ApiError(403, "forbidden", "You cannot do this."), "You cannot do this."],
  [new ApiError(503, "unavailable", "The settings cannot be written."), "The settings cannot be written."],
  [new ApiError(500, "network", "x"), "It is not certain that this was saved."],
  [new ApiError(0, "network", "x"), "It is not certain that this was saved."],
])("says what went wrong and looks again: %s", async (error, says) => {
  open("log");
  post.mockRejectedValue(error);
  await screen.findByTestId("roles-on");
  fireEvent.click(button("Turn the roles on"));
  fireEvent.click(confirm("Turn the roles on"));
  expect(await screen.findByRole("alert")).toHaveTextContent(says);
  await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
  expect(toast).not.toHaveBeenCalled();
});

it("still says that the click is uncertain when the look after it fails too", async () => {
  open("log");
  await screen.findByTestId("roles-on");
  fireEvent.click(button("Turn the roles on"));
  post.mockRejectedValue(new ApiError(0, "network", "x"));
  get.mockRejectedValue(new ApiError(0, "network", "x"));
  fireEvent.click(confirm("Turn the roles on"));
  await waitFor(() => expect(screen.getAllByRole("alert").map((p) => p.textContent)).toEqual(["It is not certain that this was saved. Reload this page and look where the project roles stand.", "What is still missing could not be loaded. Reload this page."]));
});

it("gives no button without a revision, and says so when it cannot ask", async () => {
  open("log", [], null);
  await screen.findByTestId("roles-on");
  expect(screen.queryByRole("button")).toBeNull();
  cleanup();
  get.mockRejectedValue(new Error("the line broke"));
  render(<QueryClientProvider client={new QueryClient()}><RolesOn /></QueryClientProvider>);
  expect(await screen.findByRole("alert")).toHaveTextContent("What is still missing could not be loaded. Reload this page.");
});

const DAY = [line("log_days", "on"), line("journal_days", "on")];
const counts = (questions: number, refused: number) => ({
  since: "2026-03-01T10:00:00Z", counting: true, unreadable: false, good: 0, needed: 1, enough: 150, refused: [], tied: [], apart: [], rolesNotSeen: [], actionsNotSeen: [],
  days: [["2026-03-02", questions, refused], ["2026-03-01", 2, 1], ["2026-02-28", 50, 50]].map(([day, q, r]) => ({ day, state: "running", why: null, questions: q, refused: r, tied: 0, faults: 0 })),
});
function early(without: RolesMissing[] = [], watchedSince = "2026-03-01T10:00:00Z", log = counts(5, 0)) {
  const said: RolesReady = { position: "log", revision: 4, missing: DAY, withoutDay: { missing: without, watchedSince } };
  get.mockImplementation(async (path) => (path.endsWith("role-counts") ? log : said));
  render(<QueryClientProvider client={new QueryClient()}><RolesOn /></QueryClientProvider>);
}
const EARLY = "Turn them on without a whole day";
const tick = () => screen.getByRole("checkbox", { name: "I do not wait for a whole day on Log", hidden: true });

it("without a whole day the owner ticks it, says why, and only then can turn them on", async () => {
  early();
  fireEvent.click(await screen.findByRole("button", { name: EARLY }));
  expect(await screen.findByText(/agents asked the roles 7 times\. The roles would have refused 1 of those\. This counts agents only\. What the roles would refuse a person stands on this page too, under “What the project roles would have said”/)).toBeInTheDocument();
  expect(screen.getByText("crewhub has watched its own writes without a gap since then.")).toBeInTheDocument();
  expect(tick()).not.toBeChecked();
  expect(confirm("Turn the roles on")).toBeDisabled();
  fireEvent.click(tick());
  expect(confirm("Turn the roles on")).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Why"), { target: { value: "  It cannot wait  " } });
  post.mockRejectedValue(new ApiError(409, "version_conflict", "x"));
  fireEvent.click(confirm("Turn the roles on"));
  await waitFor(() => expect(post.mock.calls).toEqual([["/api/project-access/enforcing", { to: "on", revision: 4, withoutWholeDay: true, reason: "It cannot wait" }]]));
  await screen.findByRole("alert");
  fireEvent.click(button(EARLY)); // a new opening remembers nothing
  expect(tick()).not.toBeChecked();
  expect(screen.queryByLabelText("Why")).toBeNull();
});

it("says in the window what the time since Log cannot prove and what to do, with nothing to tick", async () => {
  early([line("since_log", "on")]);
  fireEvent.click(await screen.findByRole("button", { name: EARLY }));
  expect(screen.getByText("Sentence of since_log.")).toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { hidden: true })).toBeNull();
  expect(screen.queryByRole("button", { name: "Turn the roles on", hidden: true })).toBeNull();
});

it("says that nobody watched the restart, and that Log saw nothing", async () => {
  early([], "2026-03-01T12:00:00Z", { ...counts(0, 0), days: [] });
  fireEvent.click(await screen.findByRole("button", { name: EARLY }));
  expect(await screen.findByText(/so Log says nothing yet about what they would refuse/)).toBeInTheDocument();
  expect(screen.getByText(/Nobody watched the minutes of the restart itself/)).toBeInTheDocument();
});

it.each([{ counting: false }, { unreadable: true }])("does not say that nobody asked when Log could not count: %s", async (fault) => {
  early([], undefined, { ...counts(0, 0), ...fault });
  fireEvent.click(await screen.findByRole("button", { name: EARLY }));
  expect(await screen.findByText(/^What Log counted cannot be read now/)).toBeInTheDocument();
  expect(screen.queryByText(/No agent has asked/)).toBeNull();
});

it("offers it for nothing but the day", async () => {
  early([line("boundary", "on")]);
  await screen.findByTestId("roles-on");
  expect(screen.queryByRole("button")).toBeNull();
});

it.each([["2026-03-02T08:00:00Z", 1], [null, 0]])("on the way back it points at the days of Log only when they stand on the page (since %s)", async (since, n) => {
  get.mockImplementation(async (path) => path === "/api/permissions/role-counts" ? { since } : { position: "on", revision: 1, missing: [] });
  render(<QueryClientProvider client={new QueryClient()}><RolesOn /></QueryClientProvider>);
  await screen.findByText(/You can turn them on again from there/);
  await waitFor(() => expect(get).toHaveBeenCalledWith("/api/permissions/role-counts"));
  await new Promise((done) => setTimeout(done));
  expect(screen.queryAllByText(/Which days count stands on this page/)).toHaveLength(n);
});
