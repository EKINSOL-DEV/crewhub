/* CL-854: an admin reads which built-in plugin gives no answer now, with the way to the button; the line goes when it works again. */
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";

const names = { automations: "Automations", "scheduled-tasks": "Scheduled tasks", deploy: "Deploy", releases: "Releases", milestones: "Milestones", "watchdog-nudge": "Watchdog nudges", "release-report": "Release reports" };
const state = { isAdmin: true, by: "too_late", others: "too_late", checkTrouble: null as object[] | null };
vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin: state.isAdmin }) }));
vi.mock("../api/plugins", () => ({ usePlugins: () => ({ data: { checkTrouble: state.checkTrouble, decides: Object.keys(names).map((id) => ({ id, by: id === "releases" ? state.by : state.others })) } }) }));

import { CheckTrouble } from "./CheckTrouble";

it("names every built-in plugin that is paused, to an admin only, until it works again", () => {
  const page = () => <MemoryRouter><CheckTrouble link /></MemoryRouter>;
  const { rerender } = render(page());
  const all = Object.values(names).join(", ");
  const says = () => [...screen.getByTestId("check-trouble").querySelectorAll("p")].map((p) => p.textContent);
  expect(says()).toEqual([`These built-in plugins answered too late three times, so new work there is paused: ${all}. Settings > Features has a button to try again.`]);
  expect(screen.getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/settings/features"]);
  state.by = "paused";
  rerender(page());
  expect(says()).toEqual([
    `These built-in plugins answered too late three times, so new work there is paused: ${all.replace("Releases, ", "")}. Settings > Features has a button to try again.`,
    "The built-in plugin Releases does not work now, so new work there is paused. Install or update crewhub again and start the server.",
  ]);
  state.others = "paused";
  rerender(page());
  expect(says()).toEqual([`These built-in plugins do not work now, so new work there is paused: ${all}. Install or update crewhub again and start the server.`]);
  [state.by, state.others] = ["too_late", "plugin"];
  rerender(page());
  expect(says()).toEqual(["The built-in plugin Releases answered too late three times, so new work there is paused. Settings > Features has a button to try again."]);
  state.isAdmin = false;
  rerender(page());
  expect(screen.queryByTestId("check-trouble")).toBeNull();
  state.isAdmin = true;
  for (const by of ["server", "compare", "not_compared", "plugin", "slow", "removed"]) {
    state.by = state.others = by;
    rerender(page());
    expect(screen.queryByTestId("check-trouble")).toBeNull();
  }
  state.checkTrouble = [{ id: "x", title: "“X”", state: "failed", times: 0 }];
  rerender(page());
  expect(screen.getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/settings/plugins"]);
  for (const [kind, refused] of [["failed", false], ["gone", false], ["failed_required", true], ["gone_required", true], ["missing_required", true]] as const) {
    state.checkTrouble = [{ id: "x", title: "“X”", state: kind, times: 0 }];
    rerender(page());
    const said = says().join();
    expect([said.includes("the changes it checks are refused"), said.includes("Changes go through without it")]).toEqual([refused, !refused]);
  }
  for (const [first, other] of [["failed_required", "failed"], ["gone_required", "gone"], ["missing_required", "failed"]]) {
    state.checkTrouble = [first, other].map((kind) => ({ id: "x", title: "“X”", state: kind, times: 0 }));
    rerender(page());
    expect(says()).toHaveLength(2);
    expect(says()[0]).toContain("are refused");
    expect(says()[1]).toMatch(/^The other checks of the plugin “X” .*: the changes they check go through without them\./);
  }
});
