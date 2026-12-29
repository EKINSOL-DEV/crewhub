/* CL-915: a plugin the server left out is shown as not running, with what helps, on its settings card and on its old tab. */
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { I18N } from "../i18n";
import type { LeftOutPlugin } from "../plugins/types";

const reasons: LeftOutPlugin["reason"][] = ["reserved_id", "prefix_overlap", "hook_version", "sdk_version", "check_not_allowed", "requires_left_out"];
const leftOut = reasons.map((reason, n): LeftOutPlugin => ({
  id: reason === "prefix_overlap" ? "scheduled-tasks-paused" : `p${n}`, title: `Plugin ${n}`, version: "1.0.0", reason, message: `sentence ${n}`, chain: reason === "requires_left_out" ? ["p9", "p0"] : [], strange: [],
}));
const who = { isAdmin: true };
const empty: { names?: string[] } = {};
vi.mock("../api/plugins", () => ({
  usePlugins: () => ({ isPending: false, data: { plugins: [], leftOut, builtins: [], secretsKey: "ready", emptyFolders: empty.names } }),
  useSwitchPlugin: () => ({}), useSetSecret: () => ({}), useRemoveSecret: () => ({}), useRemoveKeptSecret: () => ({}), pluginApi: () => ({}),
}));
vi.mock("../components/board/queries", () => ({ useProjectsAuthed: () => ({ data: { projects: [{ slug: "demo", name: "Demo" }] } }) }));
vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin: who.isAdmin }) }));
vi.mock("../components/Toast", () => ({ useToast: () => ({ toast: () => undefined }) }));
vi.mock("../components/board/ProjectHeader", () => ({ ProjectTabs: () => null }));
vi.mock("../mobile/ProjectBarOnly", () => ({ ProjectBarOnly: () => null }));
vi.mock("../mobile/layout", () => ({ usePageLayout: () => false }));

import PluginTabPage from "./PluginTab";
import SettingsPluginsPage from "./SettingsPlugins";

it("each left-out plugin has a card that says it is not running, why and what helps, and no switch", () => {
  render(<SettingsPluginsPage />);
  expect(screen.getByText(/^The plugins of crewhub come with the release\. A plugin is on for a project when/)).toBeInTheDocument();
  for (const plugin of leftOut) {
    const card = within(screen.getByTestId(`plugin-left-out-${plugin.id}`));
    expect(card.getByText("Not running")).toBeInTheDocument();
    for (const part of ["why", "help"]) expect(I18N.en[`plugins.leftOut.${part}.${plugin.reason}`]).toBeTruthy();
    const renamed = plugin.reason === "reserved_id" || plugin.reason === "prefix_overlap";
    expect(card.getByText(renamed ? /stays under the old name/ : /runs again once it fits/)).toBeInTheDocument();
    expect(card.queryByText(/plugins\.leftOut|\{\w+\}/)).toBeNull(); // no missing word, no unfilled place
  }
  expect(screen.getByText(/^Did this folder come with crewhub\? Then put back the folder of this version\. .* to a name that no plugin had here before: its folder, its id, and every p_p0_ name in its migrations and code/)).toBeInTheDocument();
  expect(screen.queryByText(/for example|my-/)).toBeNull(); // a name we make up may have kept switches or secrets of a plugin that is gone
  expect(screen.queryByText(/ask one/)).toBeNull();
  expect(screen.getByText("Solve Plugin 0 first.")).toBeInTheDocument(); // the end of the chain, by the title of its card
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByTestId("plugins-none")).toBeNull();
});

it("somebody who is not an admin is told to ask one", () => {
  who.isAdmin = false;
  render(<SettingsPluginsPage />);
  expect(screen.getAllByText("Only an admin can do this: ask one.")).toHaveLength(leftOut.length);
});

it("its old tab says that it is not running, not that it is unknown", () => {
  render(
    <MemoryRouter initialEntries={["/p/demo/x/p0/main"]}>
      <Routes><Route path="/p/:slug/x/:plugin/:tab" element={<PluginTabPage />} /></Routes>
    </MemoryRouter>,
  );
  expect(screen.getByTestId("plugin-left-out")).toHaveTextContent("The Plugin 0 plugin is not running");
});

it("a folder of crewhub itself with something strange in it says what to take out, and nothing about a new name", () => {
  leftOut[0] = { ...leftOut[0]!, strange: ["notes.txt", "old/", "c", "d", "e", "f"] };
  render(<SettingsPluginsPage />);
  const card = within(screen.getByTestId("plugin-left-out-p0"));
  expect(card.getByText(/does not belong there: plugins\/p0\/notes\.txt, plugins\/p0\/old\/, .*, and 1 more\.$/)).toBeInTheDocument();
  expect(card.getByText("Take that out of the folder and start crewhub again.")).toBeInTheDocument();
  expect(card.getByText(/runs again once it fits/)).toBeInTheDocument();
  expect(card.queryByText(/[Rr]ename|old name/)).toBeNull();
});

it("the empty plugin folders are named with what to do, and there is no card without one", () => {
  const { rerender } = render(<SettingsPluginsPage />);
  expect(screen.queryByTestId("plugins-empty-folders")).toBeNull();
  empty.names = ["notes", "deploy"];
  rerender(<SettingsPluginsPage />);
  const card = within(screen.getByTestId("plugins-empty-folders"));
  expect(card.getByText(/counts as not installed\. Put back what belongs in the folder and start crewhub again, or remove the folder\./)).toBeInTheDocument();
  expect(card.getAllByRole("listitem").map((li) => li.textContent)).toEqual(["plugins/notes", "plugins/deploy"]);
});
