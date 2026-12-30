/* CL-930: the line after a login says how many messages were waiting, never that they were delivered. */
import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { NeedsLoginNotice } from "./NeedsLoginNotice";

const back = [0, 1, 7].map((held) => ({ agent: `lead-${held}`, at: "2026-12-01T10:00:00Z", held }));
vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin: true }) }));
vi.mock("../api/notices", () => ({ useNeedsLogin: () => ({ data: { needsLogin: [], back } }) }));

it("says how many messages were waiting when an agent is back", () => {
  render(<NeedsLoginNotice />);
  expect(screen.getAllByTestId("needs-login-back").map((line) => line.textContent)).toEqual(["lead-0 is back.", "lead-1 is back. 1 message was waiting.", "lead-7 is back. 7 messages were waiting."]);
});
