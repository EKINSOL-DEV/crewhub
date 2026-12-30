/* CL-964: an admin reads on every page that the file of the database is gone, that nobody may restart, where the copy is and what to do with it. */
import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { HealthResponse } from "../api/types";

const state = { admin: true, data: null as HealthResponse["databaseFile"] };
vi.mock("../api/dashboard", () => ({ useDatabaseFile: (enabled: boolean) => ({ data: enabled ? state.data : undefined }) }));
vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin: state.admin }) }));
vi.mock("./Icon", () => ({ Icon: () => null }));

import { DatabaseFileNotice } from "./DatabaseFileNotice";

it("says it, where the copy is and what to do, to an admin only", () => {
  const { rerender } = render(<DatabaseFileNotice />);
  const now = (data: Partial<NonNullable<HealthResponse["databaseFile"]>>) => {
    state.data = { kind: "gone", since: "t", folder: null, copiedAt: null, damaged: false, failed: null, ...data };
    rerender(<DatabaseFileNotice />);
    return screen.getByRole("alert");
  };
  expect(screen.queryByRole("alert")).toBeNull();
  expect(now({})).toHaveTextContent("The database file of crewhub is goneDo not restart crewhub yet.");
  expect(now({})).toHaveTextContent("crewhub is making a copy of the database now.");
  expect(now({ failed: "full" })).toHaveTextContent("could not save a copy, because the disk is full.");
  const copy = { folder: "/data/crewhub-rescued-1", copiedAt: new Date(Date.now() - 5 * 60_000).toISOString() };
  expect(now({ ...copy, kind: "replaced" })).toHaveTextContent("Another file stands in the place of the crewhub database");
  expect(now(copy)).toHaveTextContent("A copy of the database was saved 5m ago, in the folder /data/crewhub-rescued-1.");
  expect(now({ ...copy, copiedAt: new Date().toISOString() })).toHaveTextContent("A copy of the database was saved just now, in the folder");
  expect(now(copy)).toHaveTextContent("wait for the next copy, stop crewhub, put that copy back, and start it.");
  expect(now({ ...copy, failed: "full" })).toHaveTextContent("A newer copy could not be made.");
  expect(now({ ...copy, damaged: true })).not.toHaveTextContent("What to do");
  state.admin = false;
  rerender(<DatabaseFileNotice />);
  expect(screen.queryByRole("alert")).toBeNull();
});
