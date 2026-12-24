/* CL-854: an admin reads which built-in plugin gives no answer now, with the way to the button; the line goes when it works again. */
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";

const names = { automations: "Automations", "scheduled-tasks": "Scheduled tasks", deploy: "Deploy", releases: "Releases", milestones: "Milestones", "watchdog-nudge": "Watchdog nudges", "release-report": "Release reports" };
const state = { isAdmin: true, by: "too_late", checkTrouble: null as object[] | null };
vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin: state.isAdmin }) }));
vi.mock("../api/plugins", () => ({ usePlugins: () => ({ data: { checkTrouble: state.checkTrouble, decides: Object.keys(names).map((id) => ({ id, by: state.by })) } }) }));

import { CheckTrouble } from "./CheckTrouble";

it("names every built-in plugin that is paused, to an admin only, until it works again", () => {
  const page = () => <MemoryRouter><CheckTrouble link /></MemoryRouter>;
  const { rerender } = render(page());
  for (const name of Object.values(names)) expect(screen.getByText(new RegExp(`^The built-in plugin ${name} answered too late three times`))).toBeInTheDocument();
  expect(screen.getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/settings/features"]);
  state.by = "paused";
  rerender(page());
  expect(screen.getAllByText(/ does not work now, so new work there is paused\./)).toHaveLength(7);
  state.isAdmin = false;
  rerender(page());
  expect(screen.queryByTestId("check-trouble")).toBeNull();
  state.isAdmin = true;
  for (const by of ["server", "compare", "not_compared", "plugin", "slow", "removed"]) {
    state.by = by;
    rerender(page());
    expect(screen.queryByTestId("check-trouble")).toBeNull();
  }
  state.checkTrouble = [{ id: "x", title: "“X”", state: "failed", times: 0 }];
  rerender(page());
  expect(screen.getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/settings/plugins"]);
});
