import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ProjectOut } from "../api/types";

const state = vi.hoisted(() => ({
  phone: false, admin: true,
  projects: { data: undefined as { projects: ProjectOut[] } | undefined, isPending: false, isError: false, isFetching: false, refetch: vi.fn() },
  create: { isPending: false, mutate: vi.fn() },
}));
vi.mock("../mobile/layout", () => ({ usePageLayout: () => state.phone }));
vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin: state.admin }) }));
vi.mock("../components/Toast", () => ({ useToast: () => ({ toast: vi.fn(), toastError: vi.fn() }) }));
vi.mock("../api/projects", () => ({ useProjects: () => state.projects }));
vi.mock("../api/principals", () => ({ usePrincipals: () => ({ data: { principals: [] } }) }));
vi.mock("../api/projectTypes", () => ({ useProjectTypes: () => [] }));
vi.mock("../api/ticketTemplates", () => ({ useResolvedTemplate: () => ({}), useTicketTemplates: () => ({}) }));
vi.mock("../api/rules", () => ({ useProjectRules: () => ({}) }));
vi.mock("../api/milestones", () => ({ useMilestoneOptions: () => ({}), useMilestonesEnabled: () => false }));
vi.mock("../api/tickets", () => ({ useCreateTicket: () => state.create, useLinkTypes: () => ({}), detectLinks: vi.fn() }));
vi.mock("../components/richtext/RichTextEditor", () => ({ default: () => null }));

import NewTicketPage from "./NewTicket";

const project = { slug: "demo", name: "Demo", lead: { id: "lead", displayName: "Lead" } } as ProjectOut;
const page = (entry = "/new") => render(<MemoryRouter initialEntries={[entry]}><NewTicketPage /></MemoryRouter>);

beforeEach(() => {
  Object.assign(state.projects, { data: undefined, isPending: false, isError: false, isFetching: false });
  state.admin = true;
  state.phone = false;
  state.create.isPending = false;
});
afterEach(() => { cleanup(); vi.clearAllMocks(); });

describe.each([false, true])("new ticket prerequisites (phone=%s)", (phone) => {
  beforeEach(() => { state.phone = phone; });

  it("waits for projects instead of showing an unusable empty picker", () => {
    state.projects.isPending = true;
    page();
    expect(screen.getByRole("status")).toHaveTextContent("Loading");
    expect(screen.queryByRole("button", { name: "Create ticket" })).toBeNull();
    expect(screen.queryByText("Create a project before adding your first ticket.")).toBeNull();
  });

  it("lets the user retry a failed project request", () => {
    state.projects.isError = true;
    page();
    expect(screen.getByRole("alert")).toHaveTextContent("Projects could not be loaded.");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(state.projects.refetch).toHaveBeenCalledOnce();
    expect(screen.queryByRole("link", { name: "Create a project" })).toBeNull();
  });

  it("links admins to project creation when no projects exist", () => {
    state.projects.data = { projects: [] };
    page();
    expect(screen.getByText("Create a project before adding your first ticket.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Create a project" })).toHaveAttribute("href", "/settings/projects/new");
  });

  it("explains how members can get a project without linking to a forbidden page", () => {
    state.admin = false;
    state.projects.data = { projects: [] };
    page();
    expect(screen.getByText(/Ask an administrator to create a project/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Create a project" })).toBeNull();
  });
});

it("keeps ticket details when the project request fails after the form was loaded", () => {
  state.projects.data = { projects: [project] };
  const view = page("/new?project=demo");
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Keep my draft" } });
  state.projects.isError = true;
  view.rerender(<MemoryRouter initialEntries={["/new?project=demo"]}><NewTicketPage /></MemoryRouter>);
  expect(screen.getByLabelText("Title")).toHaveValue("Keep my draft");
  expect(screen.getByRole("button", { name: "Create ticket" })).toBeEnabled();
});

it("requires a project that is still available and guards duplicate form submissions", () => {
  state.projects.data = { projects: [project] };
  const view = page("/new?project=missing");
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "My first ticket" } });
  const submit = screen.getByRole("button", { name: "Create ticket" });
  expect(submit).toBeDisabled();
  fireEvent.submit(submit.closest("form")!);
  expect(state.create.mutate).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Project"), { target: { value: "demo" } });
  expect(submit).toBeEnabled();
  fireEvent.submit(submit.closest("form")!);
  expect(state.create.mutate).toHaveBeenCalledOnce();
  state.create.isPending = true;
  view.rerender(<MemoryRouter initialEntries={["/new?project=missing"]}><NewTicketPage /></MemoryRouter>);
  fireEvent.submit(submit.closest("form")!);
  expect(state.create.mutate).toHaveBeenCalledOnce();
});
