/* CL-963: an admin reads on every page that the disk gets full, while there is still room; nobody else does. */
import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { HealthResponse } from "../api/types";

const state = { admin: true, data: null as HealthResponse["diskLow"] };
vi.mock("../api/dashboard", () => ({ useDiskLow: (enabled: boolean) => ({ data: enabled ? state.data : undefined }) }));
vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin: state.admin }) }));
vi.mock("./Icon", () => ({ Icon: () => null }));

import { DiskLowNotice } from "./DiskLowNotice";

it("says how much is left and only what is so, to an admin only", () => {
  const { rerender } = render(<DiskLowNotice />);
  const now = (data: Partial<NonNullable<HealthResponse["diskLow"]>>) => {
    state.data = { free: 600 * 1024 ** 2, database: true, uploadsRefused: false, noRoomForCopy: false, ...data };
    rerender(<DiskLowNotice />);
    return screen.getByRole("alert").textContent;
  };
  const title = "The disk with crewhub's data is almost full: 600.0 MB left.";
  const todo = "Free some space on the computer that runs crewhub; when it is full, nobody can sign in or save anything.";
  expect(screen.queryByRole("alert")).toBeNull();
  expect(now({})).toBe(title + todo);
  expect(now({ uploadsRefused: true, noRoomForCopy: true })).toBe(`${title}Uploads are refused already.${todo}`);
  expect(now({ free: 5.5 * 1024 ** 3, noRoomForCopy: true })).toBe(`${title.replace("600.0 MB", "5.5 GB")}There is no room for a copy of the database.${todo}`);
  expect(now({ uploadsRefused: true, database: false })).toBe(`${title}Uploads are refused already.Free some space on the computer that runs crewhub.`);
  state.admin = false;
  rerender(<DiskLowNotice />);
  expect(screen.queryByRole("alert")).toBeNull();
});
