/* CL-925: an admin sees what waits longer than 30 minutes, for whom, since when, why, and whether the coordinator was told; what stands still on purpose is no alarm. */
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { LateResponse } from "../api/types";

const state = { admin: true, data: { late: [], apart: [], coordinator: "nobody", watcherSilentSince: null } as LateResponse };
vi.mock("../api/notices", () => ({ useLateDeliveries: (enabled: boolean) => ({ data: enabled ? state.data : undefined }) }));
vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin: state.admin }) }));
vi.mock("./Icon", () => ({ Icon: () => null }));

import { LateNotice } from "./LateNotice";

afterEach(cleanup);
const ago = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();

it("says how many, for whom, since when, why and whether the coordinator was told, to an admin only", () => {
  const { rerender } = render(<LateNotice />);
  expect(screen.queryByTestId("late-deliveries")).toBeNull();
  const off = { agent: "shop-lead", count: 4, since: ago(300), why: "off" as const };
  state.data = { late: [], apart: [off], coordinator: "nobody", watcherSilentSince: null };
  rerender(<LateNotice />);
  expect(screen.queryByRole("alert")).toBeNull(); // on purpose: said, but no alarm
  expect(screen.getByRole("status")).toHaveTextContent("shop-lead: 4, not delivered because this agent is switched off.");
  state.data = {
    late: [
      { agent: "press-lead", count: 12, since: ago(125), delivered: ago(180), inTheWay: "input", why: "not_picked_up" },
      { agent: "loop-lead", count: 1, since: ago(40), delivered: null, inTheWay: "question", why: "not_picked_up" },
    ],
    apart: [off],
    coordinator: "not_told", watcherSilentSince: null,
  };
  rerender(<LateNotice />);
  const notice = screen.getByRole("alert");
  expect(notice).toHaveTextContent("13 ticket notices or chat messages have not reached your agents for over 30 minutes");
  expect(notice).toHaveTextContent("press-lead: 12, waiting for 2h. The last ticket notice reached it 3h ago. Its input field is full: send or clear the text that stands there.");
  expect(notice).toHaveTextContent("loop-lead: 1, waiting for 40m. No ticket notice ever reached it. It has a question open in its terminal: answer it there.");
  expect(notice).toHaveTextContent("The coordinator has not been told");
  state.admin = false;
  rerender(<LateNotice />);
  expect(screen.queryByTestId("late-deliveries")).toBeNull();
});

it("says since when the service is silent, also when nothing waits yet", () => {
  state.admin = true;
  state.data = { late: [], apart: [], coordinator: "nobody", watcherSilentSince: ago(16) };
  const { rerender } = render(<LateNotice />);
  const notice = screen.getByRole("alert");
  expect(notice).toHaveTextContent("New messages do not reach your agents");
  expect(notice).toHaveTextContent("The service that delivers messages has stopped.");
  expect(notice).toHaveTextContent("Nothing was heard from it for 16m.");
  expect(notice).not.toHaveTextContent("No agent is the coordinator"); // nothing waits: nobody has to be told
  state.data = { ...state.data, late: [{ agent: "press-lead", count: 2, since: ago(40), delivered: null, inTheWay: null, why: "watcher_silent" }] };
  rerender(<LateNotice />);
  expect(screen.getByRole("alert")).toHaveTextContent("2 ticket notices or chat messages have not reached your agents for over 30 minutes");
  expect(screen.getByRole("alert").textContent?.match(/has stopped/g)).toHaveLength(1);
});
