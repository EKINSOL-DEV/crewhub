/* CL-854: an admin sees what is live, prepares a draft, sees what it changes, publishes it with a reason and goes back. The page is the real one; only the requests are answered here, by the server's rules
   (a page that is behind is refused, publishing empties the draft, going back is a new version). */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { PluginSettingRevisionOut, PluginSettingSectionOut } from "../api/types";

const FIELDS = [
  { name: "greeting", title: "Greeting", type: "text", default: "Hello", maxLength: 40, min: 0, max: 1000000, choices: [] },
  { name: "days", title: "Days", type: "number", default: 7, maxLength: 200, min: 1, max: 30, choices: [] },
  { name: "loud", title: "Loud", type: "switch", default: false, maxLength: 200, min: 0, max: 1000000, choices: [] },
  { name: "tone", title: "Tone", type: "choice", default: "warm", maxLength: 200, min: 0, max: 1000000, choices: ["warm", "dry"] },
] satisfies PluginSettingSectionOut["fields"];
const DEFAULTS = { greeting: "Hello", days: 7, loud: false, tone: "warm" };
const who = { isAdmin: true };
const said: string[] = [];
let section: PluginSettingSectionOut;
let hasSettings = true;
let sent: { method: string; path: string; body: Record<string, unknown> }[] = [];
let refuse: { status: number; code: string; message: string; detail?: unknown } | null = null; // the next change only
let loadFails = false;
let lands = false; // the next refused change was saved all the same, as after a fault on the way back
let hold: Promise<void> | null = null; // the answer to a change waits for this

vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin: who.isAdmin }) }));
vi.mock("../components/board/queries", () => ({ useProjectsAuthed: () => ({ data: { projects: [] } }) }));
vi.mock("../components/Toast", () => ({ useToast: () => ({ toast: (text: string) => said.push(text) }) }));
vi.mock("../api/principals", () => ({ usePrincipals: () => ({ data: { principals: [{ id: "u1", displayName: "Alice" }, { id: "u2", displayName: "Bob" }] } }) }));
vi.mock("./CheckTrouble", () => ({ CheckTrouble: () => null }));

import SettingsPluginsPage from "../pages/SettingsPlugins";

const answer = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const error = (e: NonNullable<typeof refuse>) => answer({ error: { detail: null, ...e } }, e.status);

function publish(values: PluginSettingSectionOut["values"], reason: string, backTo: number | null, by = "u1") {
  const version: PluginSettingRevisionOut = { revision: section.revision + 1, values, pluginVersion: "1.0.0", backTo, reason, publishedBy: by, publishedAt: "2026-03-04T10:00:00Z" };
  section = { ...section, revision: version.revision, values: { ...DEFAULTS, ...values }, history: [version, ...section.history] };
}
const draft = (values: PluginSettingSectionOut["values"] | null, by = "u1") => {
  section = { ...section, draftRev: section.draftRev + 1, draft: values && { values: { ...DEFAULTS, ...values }, basedOn: section.revision, savedBy: by, savedAt: "2026-03-05T10:00:00Z" } };
};

function serve(url: string, init?: RequestInit): Response {
  const method = init?.method ?? "GET";
  if (url === "/api/plugins") {
    const plugin = { id: "demo", title: "Demo", version: "1.0.0", contributes: { projectTabs: [], ticketCards: [] }, secrets: [], hasSettings, asksToListen: false, listens: false, statuses: [], forAgents: "Plans the presses." };
    return answer({ plugins: [plugin], leftOut: [], builtins: [], secretsKey: "ready", hasPluginReviews: false, keptSecrets: [] });
  }
  if (method === "GET") {
    sent.push({ method, path: url, body: {} });
    return loadFails ? error({ status: 500, code: "internal_error", message: "no" }) : answer({ sections: [section] });
  }
  const body = JSON.parse(String(init?.body)) as { draftRev: number; revision: number; values: PluginSettingSectionOut["values"]; reason: string; to: number };
  sent.push({ method, path: url, body });
  if (refuse) { const e = refuse; refuse = null; if (lands) draft(body.values); return error(e); }
  if (body.draftRev !== section.draftRev || body.revision !== section.revision) return error({ status: 409, code: "version_conflict", message: "stale" });
  switch (url.split("/").pop()) {
    case "draft": draft(body.values); break;
    case "discard": draft(null); break;
    case "publish": publish(section.draft!.values, body.reason, null); draft(null); break;
    default: publish(section.history.find((h) => h.revision === body.to)!.values, body.reason, body.to);
  }
  return answer(section);
}

// A date of another year is shown with its year, so these tests have their own day. Only the date stands still, timers go on.
beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-03-06T10:00:00Z") }); });
afterEach(() => { vi.useRealTimers(); });

beforeEach(() => {
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) { this.open = true; };
  HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) { this.open = false; };
  who.isAdmin = true; hasSettings = true; refuse = null; loadFails = false; lands = false; hold = null; sent = []; said.length = 0;
  section = { id: "texts", title: "Texts", fields: FIELDS, revision: 0, values: DEFAULTS, draftRev: 0, draft: null, history: [] };
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => init?.method && init.method !== "GET" && hold ? hold.then(() => serve(url, init)) : Promise.resolve(serve(url, init)));
});

const page = () => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retryDelay: 0 } } })}><SettingsPluginsPage /></QueryClientProvider>);
const open = async () => { page(); return within(await screen.findByTestId("plugin-settings-demo-texts")); };
const press = (name: string, at: Pick<typeof screen, "getByRole"> = screen) => fireEvent.click(at.getByRole("button", { name }));
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const changes = () => sent.filter((s) => s.method !== "GET");
const dialog = () => within(screen.getByRole("dialog"));

it("shows what the plugin says to agents, with the version that says it", async () => {
  page();
  const at = await screen.findByTestId("plugin-for-agents-demo");
  expect(at).toHaveTextContent("Version 1.0.0 says this to the agents of a project where it is on:Plans the presses.");
});

it("shows the defaults, and a change is only a draft until it is published with a reason", async () => {
  const at = await open();
  expect(at.getByText("Live now: the defaults of the plugin. Nothing was published yet.")).toBeInTheDocument();
  expect(at.getByText("Days").parentElement).toHaveTextContent("Days7");
  expect(at.getByText("Loud").parentElement).toHaveTextContent("LoudOff");
  press("Change");
  expect(screen.getByText("A whole number from 1 to 30. Default: 7")).toBeInTheDocument();
  type("Greeting", "Good day"); type("Days", "3"); type("Tone", "dry");
  fireEvent.click(screen.getByLabelText("Loud"));
  press("Save draft");
  const box = within(await screen.findByTestId("plugin-draft-texts"));
  expect(changes()).toEqual([{ method: "PUT", path: "/api/plugin-settings/demo/texts/draft", body: { draftRev: 0, revision: 0, values: { greeting: "Good day", days: 3, loud: true, tone: "dry" } } }]);
  expect(said).toEqual(["Draft saved. It is not live yet."]);
  expect(box.getByText("Not live yet")).toBeInTheDocument();
  expect(box.getByText("Saved by Alice on 5 Mar.")).toBeInTheDocument();
  expect(box.getByText("Greeting").parentElement).toHaveTextContent("GreetingNowHelloNewGood day");
  expect(box.getByText("Loud").parentElement).toHaveTextContent("LoudNowOffNewOn");
  expect(at.getByText(/^Live now: the defaults/)).toBeInTheDocument();

  press("Publish");
  expect(screen.getByRole("dialog")).toHaveTextContent("Publish Texts?");
  expect(screen.getByRole("dialog")).toHaveTextContent("DaysNow7New3");
  expect(dialog().getByRole("button", { name: "Publish" })).toBeDisabled();
  type("Reason", "  ");
  expect(dialog().getByRole("button", { name: "Publish" })).toBeDisabled();
  type("Reason", " Spring texts ");
  press("Publish", dialog());
  expect(await at.findByText("Live now: version 1, published by Alice on 4 Mar.")).toBeInTheDocument();
  expect(changes()[1]).toEqual({ method: "POST", path: "/api/plugin-settings/demo/texts/publish", body: { draftRev: 1, revision: 0, reason: "Spring texts" } });
  expect(at.getByText("Reason: Spring texts")).toBeInTheDocument();
  expect(at.getByText("Greeting").parentElement).toHaveTextContent("GreetingGood day");
  expect(screen.queryByTestId("plugin-draft-texts")).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(said[1]).toBe("Version 1 is live.");
});

it("only what differs is shown, and a draft that changes nothing says so", async () => {
  draft({ days: 9 });
  const at = await open();
  const box = within(screen.getByTestId("plugin-draft-texts"));
  expect(at.getAllByText("Days")[0].parentElement).toHaveTextContent("Days7"); // what is live stays what it is
  expect(box.getByText("Days")).toBeInTheDocument();
  expect(box.queryByText("Greeting")).toBeNull();
  press("Change the draft");
  expect(screen.getByLabelText("Days")).toHaveValue("9"); // the draft goes on, not what is live
  type("Days", "7");
  press("Save draft");
  expect(await screen.findByText("This draft has the same values as what is live.")).toBeInTheDocument();
});

it("a wrong number is said at its field and nothing is sent; so is a refusal that names a field, and what was typed stays", async () => {
  await open();
  press("Change");
  for (const wrong of ["", "31", "0", "2.5", "1e1", "many"]) {
    type("Days", wrong); press("Save draft");
    expect(screen.getByRole("alert")).toHaveTextContent("Enter a whole number from 1 to 30.");
    expect(screen.getByLabelText("Days")).toHaveAttribute("aria-invalid", "true");
  }
  expect(changes()).toEqual([]);
  type("Days", "30"); type("Greeting", "abc");
  refuse = { status: 422, code: "validation_error", message: "Greeting looks like a key: settings hold no secrets", detail: { field: "greeting" } };
  press("Save draft");
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Greeting looks like a key: settings hold no secrets"));
  expect(screen.getByLabelText("Greeting")).toHaveAttribute("aria-invalid", "true");
  expect(screen.getByLabelText("Greeting")).toHaveValue("abc");
  expect(said).toEqual([]);
});

it("somebody else saved first: nothing is overwritten, theirs is shown, and what was typed stays for a second save", async () => {
  await open();
  press("Change");
  type("Greeting", "Mine");
  draft({ greeting: "Theirs" }, "u2");
  press("Save draft");
  expect(await screen.findByRole("alert")).toHaveTextContent("Somebody else changed these settings, so nothing was saved. What you typed is still here.");
  expect(section.draft?.values.greeting).toBe("Theirs");
  const box = within(screen.getByTestId("plugin-draft-texts"));
  expect(box.getByText("Saved by Bob on 5 Mar.")).toBeInTheDocument();
  expect(box.getByText("Theirs")).toBeInTheDocument();
  expect(screen.getByLabelText("Greeting")).toHaveValue("Mine");
  press("Save draft");
  await waitFor(() => expect(section.draft?.values.greeting).toBe("Mine"));
});

it("a version that went live meanwhile stops Publish: the window closes, the page says why and shows it", async () => {
  draft({ days: 9 });
  const at = await open();
  press("Publish");
  type("Reason", "mine");
  publish({ days: 20 }, "theirs", null, "u2");
  press("Publish", dialog());
  expect(await at.findByRole("alert")).toHaveTextContent("Somebody else changed these settings, so nothing was changed now.");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(section.revision).toBe(1);
  expect(at.getByText("Live now: version 1, published by Bob on 4 Mar.")).toBeInTheDocument();
  expect(at.getByText("Version 1 went live after this draft was saved. Publishing the draft replaces it.")).toBeInTheDocument();
  expect(within(screen.getByTestId("plugin-draft-texts")).getByText("Days").parentElement).toHaveTextContent("DaysNow20New9");
});

it("the window sends what it showed, also when the page was read again behind it", async () => {
  draft({ days: 9 });
  const client = new QueryClient();
  render(<QueryClientProvider client={client}><SettingsPluginsPage /></QueryClientProvider>);
  const at = within(await screen.findByTestId("plugin-settings-demo-texts"));
  press("Publish");
  type("Reason", "mine");
  draft({ days: 25 }, "u2");
  await client.invalidateQueries({ queryKey: ["plugin-settings", "demo"] });
  await waitFor(() => expect(within(screen.getByTestId("plugin-draft-texts")).getByText("25")).toBeInTheDocument());
  expect(screen.getByRole("dialog")).toHaveTextContent("DaysNow7New9");
  press("Publish", dialog());
  expect(await at.findByRole("alert")).toHaveTextContent("Somebody else changed these settings");
  expect(section.revision).toBe(0);
});

it("the form is held to what was there when it opened, also when the page was read again behind it", async () => {
  const client = new QueryClient();
  render(<QueryClientProvider client={client}><SettingsPluginsPage /></QueryClientProvider>);
  await screen.findByTestId("plugin-settings-demo-texts");
  press("Change");
  type("Days", "9");
  draft({ days: 25 }, "u2");
  await client.invalidateQueries({ queryKey: ["plugin-settings", "demo"] });
  await screen.findByTestId("plugin-draft-texts");
  press("Save draft");
  expect(await screen.findByRole("alert")).toHaveTextContent("Somebody else changed these settings, so nothing was saved.");
  expect(section.draft?.values.days).toBe(25);
  expect(screen.getByLabelText("Days")).toHaveValue("9");
});

it("the server's own sentence when the plugin has changed; after a fault the window stays with the reason", async () => {
  draft({ days: 20 });
  const at = await open();
  press("Publish");
  type("Reason", "why");
  refuse = { status: 500, code: "fault_nothing_saved", message: "x" };
  press("Publish", dialog());
  expect(await dialog().findByRole("alert")).toHaveTextContent("so nothing was saved");
  expect(screen.getByLabelText("Reason")).toHaveValue("why");
  refuse = { status: 409, code: "conflict", message: "The plugin has changed: Days is between 1 and 10. Save a new draft first.", detail: { field: "days" } };
  press("Publish", dialog());
  expect(await at.findByText("The plugin has changed: Days is between 1 and 10. Save a new draft first.")).toBeInTheDocument();
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("a refused reason is said at the reason", async () => {
  draft({ days: 20 });
  await open();
  press("Publish");
  type("Reason", "why");
  refuse = { status: 422, code: "validation_error", message: "The reason is plain text without a key", detail: { field: "reason" } };
  press("Publish", dialog());
  expect(await dialog().findByRole("alert")).toHaveTextContent("The reason is plain text without a key");
  expect(screen.getByLabelText("Reason")).toHaveAttribute("aria-invalid", "true");
});

it("discarding asks first", async () => {
  draft({ days: 9 });
  await open();
  press("Discard draft");
  expect(screen.getByText("Discard this draft? What is live stays live.")).toBeInTheDocument();
  press("Cancel");
  expect(changes()).toEqual([]);
  press("Discard draft"); press("Confirm");
  await waitFor(() => expect(screen.queryByTestId("plugin-draft-texts")).toBeNull());
  expect(changes()).toEqual([{ method: "POST", path: "/api/plugin-settings/demo/texts/discard", body: { draftRev: 1, revision: 0 } }]);
  expect(said).toEqual(["Draft discarded."]);
});

it("goes back to an earlier version with a reason, as a new version, and the draft stays", async () => {
  publish({ greeting: "First" }, "one", null); // from before the plugin had the other fields
  publish({ greeting: "Second", days: 2 }, "two", null, "u2");
  draft({ days: 30 });
  const at = await open();
  const history = within(screen.getByTestId("plugin-history-texts"));
  expect(history.getByText("Version 1, published by Alice on 4 Mar.")).toBeInTheDocument();
  expect(history.getByText("Reason: one")).toBeInTheDocument();
  expect(history.queryByText(/Version 2/)).toBeNull(); // that one is live
  expect(history.queryByText(/Older versions/)).toBeNull();
  fireEvent.click(history.getByRole("button", { name: "Go back to version 1", hidden: true }));
  expect(screen.getByRole("dialog")).toHaveTextContent("Go back to version 1?");
  expect(screen.getByRole("dialog")).toHaveTextContent("Your draft stays as it is.");
  expect(screen.getByRole("dialog")).toHaveTextContent("GreetingNowSecondNewFirst");
  expect(screen.getByRole("dialog")).toHaveTextContent("DaysNow2New7");
  type("Reason", "better");
  press("Go back to version 1", dialog());
  expect(await at.findByText("Live now: version 3, published by Alice on 4 Mar.")).toBeInTheDocument();
  expect(changes()).toEqual([{ method: "POST", path: "/api/plugin-settings/demo/texts/back", body: { draftRev: 1, revision: 2, reason: "better", to: 1 } }]);
  expect(at.getByText("Reason: better")).toBeInTheDocument();
  expect(at.getByText("It brought back version 1.")).toBeInTheDocument();
  expect(at.getByText("Texts")).toHaveFocus(); // the button that was pressed is gone
  expect(screen.getByTestId("plugin-draft-texts")).toBeInTheDocument();
});

it("says that older versions are not shown, and that a published value no longer fits", async () => {
  for (let n = 0; n < 3; n++) publish({ days: 25 }, `r${n}`, null);
  section = { ...section, history: section.history.slice(0, 2), values: { ...section.values, days: 7 } };
  const at = await open();
  expect(at.getByText("Older versions are kept, but not shown here.")).toBeInTheDocument();
  expect(at.getByText("The published value of Days does not fit this version of the plugin, so its default counts.")).toBeInTheDocument();
  expect(at.queryByText(/value of Greeting/)).toBeNull();
});

it("a line break, which the server refuses, is said at its field and is not dropped without a word", async () => {
  draft({ greeting: "one\ntwo" }); // as a default of the plugin can be
  await open();
  press("Change the draft");
  expect(screen.getByLabelText("Greeting")).toHaveValue("one\ntwo");
  press("Save draft");
  expect(screen.getByRole("alert")).toHaveTextContent("A line break cannot be saved here. Put the text on one line.");
  expect(changes()).toEqual([]);
  type("Greeting", "one two");
  press("Save draft");
  await waitFor(() => expect(section.draft?.values.greeting).toBe("one two"));
});

it("after a fault nothing of somebody else is overwritten without a word: theirs is shown, it is said, and what was typed stays", async () => {
  await open();
  press("Change");
  type("Greeting", "Mine");
  draft({ greeting: "Theirs" }, "u2");
  refuse = { status: 500, code: "internal_error", message: "x" };
  press("Save draft");
  expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong in crewhub, and somebody else changed these settings meanwhile. What you typed is still here, but it is not what is saved now. Look at what is there now, then save again.");
  expect(within(screen.getByTestId("plugin-draft-texts")).getByText("Theirs")).toBeInTheDocument();
  expect(screen.getByLabelText("Greeting")).toHaveValue("Mine");
  expect(section.draft?.values.greeting).toBe("Theirs");
  press("Save draft"); // told now, so this one is meant
  await waitFor(() => expect(section.draft?.values.greeting).toBe("Mine"));
});

it("after a fault whose page could not be read again, a second save is refused when somebody was first", async () => {
  await open();
  press("Change");
  type("Greeting", "Mine");
  draft({ greeting: "Theirs" }, "u2");
  refuse = { status: 500, code: "internal_error", message: "x" }; loadFails = true;
  press("Save draft");
  expect(await screen.findByRole("alert")).toHaveTextContent("Look whether your change was saved");
  loadFails = false;
  press("Save draft");
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Somebody else changed these settings, so nothing was saved."));
  expect(section.draft?.values.greeting).toBe("Theirs");
});

it("after a fault that saved the draft all the same, it is not called somebody else's, and saving goes on", async () => {
  await open();
  press("Change");
  type("Greeting", "Mine");
  refuse = { status: 500, code: "internal_error", message: "x" }; lands = true;
  press("Save draft");
  expect(await screen.findByRole("alert")).toHaveTextContent("Look whether your change was saved");
  expect(screen.queryByText(/[Ss]omebody else/)).toBeNull();
  type("Greeting", "Mine too");
  press("Save draft");
  await waitFor(() => expect(section.draft?.values.greeting).toBe("Mine too"));
});

it("the focus goes into the named form, and to the section when the form or the draft is gone or a discard is refused", async () => {
  await open();
  press("Change");
  expect(screen.getByLabelText("Greeting")).toHaveFocus();
  expect(screen.getByRole("form", { name: "Change Texts" })).toContainElement(screen.getByLabelText("Greeting"));
  type("Days", "9");
  press("Save draft");
  await screen.findByTestId("plugin-draft-texts");
  expect(screen.getByText("Texts")).toHaveFocus();
  press("Change the draft");
  expect(screen.getByLabelText("Greeting")).toHaveFocus();
  press("Cancel");
  expect(screen.getByText("Texts")).toHaveFocus();
  press("Discard draft");
  refuse = { status: 409, code: "conflict", message: "There is no draft" };
  press("Confirm");
  expect(await screen.findByRole("alert")).toHaveTextContent("There is no draft");
  expect(screen.getByText("Texts")).toHaveFocus();
});

it("a refused Publish gives the focus to the section, also when its button is gone", async () => {
  draft({ days: 9 });
  await open();
  screen.getByRole("button", { name: "Publish" }).focus();
  press("Publish");
  type("Reason", "mine");
  draft(null, "u2");
  press("Publish", dialog());
  expect(await screen.findByRole("alert")).toHaveTextContent("Somebody else changed these settings");
  expect(screen.queryByRole("button", { name: "Publish" })).toBeNull();
  expect(screen.getByText("Texts")).toHaveFocus();
});

it("Discard throws away only the draft it asked about", async () => {
  draft({ days: 9 });
  const client = new QueryClient();
  render(<QueryClientProvider client={client}><SettingsPluginsPage /></QueryClientProvider>);
  await screen.findByTestId("plugin-settings-demo-texts");
  press("Discard draft");
  draft({ days: 25 }, "u2");
  await client.invalidateQueries({ queryKey: ["plugin-settings", "demo"] });
  await waitFor(() => expect(within(screen.getByTestId("plugin-draft-texts")).getByText("25")).toBeInTheDocument());
  press("Confirm");
  expect(await screen.findByRole("alert")).toHaveTextContent("Somebody else changed these settings, so nothing was changed now.");
  expect(section.draft?.values.days).toBe(25);
});

it("the question of Discard closes when a form or a window opens, and a draft made on this page can be discarded", async () => {
  await open();
  press("Change");
  type("Days", "9");
  press("Save draft");
  await screen.findByTestId("plugin-draft-texts");
  press("Discard draft");
  press("Change the draft");
  expect(screen.getByLabelText("Greeting")).toHaveFocus();
  type("Days", "10");
  press("Save draft");
  await waitFor(() => expect(section.draft?.values.days).toBe(10));
  await screen.findByRole("button", { name: "Discard draft" });
  expect(screen.queryByText(/^Discard this draft/)).toBeNull();
  press("Discard draft");
  press("Publish");
  expect(screen.queryByText(/^Discard this draft/)).toBeNull();
  press("Cancel", dialog());
  press("Discard draft"); press("Confirm");
  await waitFor(() => expect(section.draft).toBeNull());
  expect(said.at(-1)).toBe("Draft discarded.");
  expect(screen.queryByRole("alert")).toBeNull();
});

it("a fault after the window was closed is still told, and no other window opens before the answer", async () => {
  publish({ days: 2 }, "one", null);
  publish({ days: 3 }, "two", null);
  draft({ days: 9 });
  await open();
  let go = () => {};
  hold = new Promise((done) => { go = done; });
  press("Publish");
  type("Reason", "why");
  refuse = { status: 500, code: "internal_error", message: "x" };
  press("Publish", dialog());
  await waitFor(() => expect(dialog().getByRole("button", { name: "Publish" })).toBeDisabled());
  press("Close", dialog());
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByText("Texts")).toHaveFocus(); // the button it came from cannot take it now
  expect(within(screen.getByTestId("plugin-history-texts")).getByRole("button", { name: "Go back to version 1", hidden: true })).toBeDisabled();
  go();
  expect(await screen.findByRole("alert")).toHaveTextContent("Look whether your change was saved");
});

it("the text of a plugin or a person is text, never HTML", async () => {
  const evil = (n: number) => `<img src="x" alt="e${n}"><b>e${n}</b>`;
  const [title, name, usual, choice, value, reason, other] = [1, 2, 3, 4, 5, 6, 7].map(evil);
  const fields = [{ ...FIELDS[0], title: name, default: usual, maxLength: 200 }, { ...FIELDS[3], choices: ["warm", choice] }];
  const first = { greeting: value, tone: choice };
  const version = (revision: number, why: string) => ({ revision, values: first, pluginVersion: "1.0.0", backTo: null, reason: why, publishedBy: "u1", publishedAt: "2026-03-04T10:00:00Z" });
  section = { id: "texts", title, fields, revision: 2, values: first, draftRev: 1, draft: { values: { greeting: usual, tone: "warm" }, basedOn: 2, savedBy: "u1", savedAt: "2026-03-05T10:00:00Z" }, history: [version(2, reason), version(1, other)] };
  const at = await open();
  const clean = () => expect(document.querySelectorAll("img, b")).toHaveLength(0);
  expect(at.getByRole("heading", { name: title })).toBeInTheDocument();
  expect(at.getAllByText(name)).toHaveLength(2); // live and draft
  for (const text of [value, choice]) expect(at.getAllByText(text)).toHaveLength(2);
  for (const text of [`Reason: ${reason}`, `Reason: ${other}`, usual]) expect(at.getByText(text)).toBeInTheDocument();
  clean();
  press("Publish");
  expect(screen.getByRole("dialog")).toHaveTextContent(`Publish ${title}?`);
  clean();
  press("Cancel", dialog());
  press("Change the draft");
  expect(screen.getByText(`Default: ${usual}`)).toBeInTheDocument();
  expect(screen.getByRole("option", { name: choice })).toBeInTheDocument();
  clean();
});

it("each section has its own name for a screen reader", async () => {
  await open();
  expect(within(screen.getByRole("region", { name: "Texts" })).getByRole("button", { name: "Change" })).toBeInTheDocument();
  expect(within(screen.getByRole("region", { name: "Settings" })).getByRole("region", { name: "Texts" })).toBeInTheDocument();
});

it("loading that failed is said, with a way to try again", async () => {
  loadFails = true;
  page();
  expect(await screen.findByText("The settings of this plugin could not be loaded.")).toBeInTheDocument();
  loadFails = false;
  press("Reload");
  expect(await screen.findByTestId("plugin-settings-demo-texts")).toBeInTheDocument();
});

it("nobody but an admin sees or asks it, and a plugin without settings has none of it", async () => {
  who.isAdmin = false;
  const { unmount } = page();
  await screen.findByTestId("plugin-demo");
  expect(screen.queryByTestId("plugin-settings-demo")).toBeNull();
  unmount();
  who.isAdmin = true; hasSettings = false;
  page();
  await screen.findByTestId("plugin-demo");
  expect(screen.queryByTestId("plugin-settings-demo")).toBeNull();
  expect(sent).toEqual([]);
});
