import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { TicketSummary } from "../api/types";

const state = vi.hoisted(() => ({
  phone: false,
  list: {
    isPending: false, isError: false, isSuccess: false, isFetching: false,
    isFetchNextPageError: false, isFetchingNextPage: false, hasNextPage: false,
    data: undefined as { pages: { tickets: TicketSummary[] }[] } | undefined,
    refetch: vi.fn(), fetchNextPage: vi.fn(),
  },
}));
vi.mock("../mobile/layout", () => ({ usePageLayout: () => state.phone }));
vi.mock("../mobile/projectBar", () => ({ useProjectBar: () => undefined }));
vi.mock("../api/tickets", () => ({ useTicketList: () => state.list }));
vi.mock("../state/session", () => ({ useSession: () => ({ principal: null }) }));
vi.mock("../components/board/ArchivedProject", () => ({ useProjectState: () => ({ state: "active", archived: null }) }));
vi.mock("../components/board/ProjectHeader", () => ({ ProjectTabs: () => null }));
vi.mock("../components/board/FilterBar", () => ({ FilterBar: ({ count }: { count: number | null }) => <span data-testid="count">{count}</span> }));
vi.mock("../components/ticket/RejectDialog", () => ({ useRejectDialog: () => ({ dialog: null }) }));
vi.mock("../components/ticket/TicketContextMenu", () => ({ TicketContextMenu: () => null }));

import ListPage from "./List";

const ticket = {
  id: "ticket-1", key: "DEMO-1", title: "My first ticket", priority: "normal", status: "backlog",
  labels: [], assignee: null, waitingOn: null, openQuestions: 0, resolution: null,
  project: { slug: "demo", name: "Demo" }, updatedAt: "2026-12-01T10:00:00Z",
} as unknown as TicketSummary;
const page = () => render(<MemoryRouter><ListPage /></MemoryRouter>);

beforeEach(() => {
  Object.assign(state.list, {
    isPending: false, isError: false, isSuccess: false, isFetching: false,
    isFetchNextPageError: false, isFetchingNextPage: false, hasNextPage: false, data: undefined,
  });
});
afterEach(() => { cleanup(); vi.clearAllMocks(); });

describe.each([false, true])("list states (phone=%s)", (phone) => {
  beforeEach(() => { state.phone = phone; });

  it("announces the first load instead of claiming there are zero tickets", () => {
    state.list.isPending = true;
    page();
    expect(screen.getByRole("status")).toHaveTextContent("Loading");
    expect(screen.queryByText("No tickets match.")).toBeNull();
    if (!phone) expect(screen.getByTestId("count")).toBeEmptyDOMElement();
  });

  it("offers a retry when the initial ticket request fails", () => {
    state.list.isError = true;
    page();
    expect(screen.getByRole("alert")).toHaveTextContent("Tickets could not be loaded.");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(state.list.refetch).toHaveBeenCalledOnce();
    expect(state.list.fetchNextPage).not.toHaveBeenCalled();
    expect(screen.queryByText("No tickets match.")).toBeNull();
  });

  it("keeps loaded tickets when refresh fails", () => {
    state.list.data = { pages: [{ tickets: [ticket] }] };
    state.list.isError = true;
    page();
    expect(screen.getByRole("alert")).toHaveTextContent("Tickets could not be refreshed.");
    expect(screen.getByText("My first ticket")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(state.list.refetch).toHaveBeenCalledOnce();
  });

  it("retries the next page, retaining loaded rows, when Load more fails", () => {
    state.list.data = { pages: [{ tickets: [ticket] }] };
    Object.assign(state.list, { isError: true, isFetchNextPageError: true, hasNextPage: true });
    page();
    expect(screen.getByRole("alert")).toHaveTextContent("More tickets could not be loaded.");
    expect(screen.getByText("My first ticket")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(state.list.fetchNextPage).toHaveBeenCalledOnce();
    expect(state.list.refetch).not.toHaveBeenCalled();
  });

  it("shows the empty state only after a successful empty response", () => {
    state.list.data = { pages: [{ tickets: [] }] };
    state.list.isSuccess = true;
    page();
    expect(screen.getByText("No tickets match.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
