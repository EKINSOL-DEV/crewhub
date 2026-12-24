/* CL-859: an admin sees on every page that nobody is nudged; nobody else does, and nothing is said while it works. */
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const state = { admin: true, waits: true };
vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin: state.admin }) }));
vi.mock("../api/plugins", () => ({ usePlugins: () => ({ data: { builtins: [{ id: "watchdog-nudge", state: "unavailable", waits: state.waits }] } }) }));

import { NudgesNotice } from "./NudgesNotice";

afterEach(cleanup);

it("tells an admin, and only while the nudges wait", () => {
  render(<NudgesNotice />);
  expect(screen.getByRole("alert")).toHaveTextContent("Nobody is nudged");
  for (const next of [{ admin: false, waits: true }, { admin: true, waits: false }]) {
    cleanup();
    Object.assign(state, next);
    render(<NudgesNotice />);
    expect(screen.queryByRole("alert")).toBeNull();
  }
});
