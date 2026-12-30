import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render } from "@testing-library/react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { expect, test, vi } from "vitest";
import { keys } from "../api/keys";
import { SessionProvider } from "../state/session";
import { ApiError } from "../api/client";
import { DirectoryProvider, useDirectory } from "./Directory";
import { IntakePage, RestrictedRequests } from "./IntakePage";

vi.mock("../components/board/ProjectHeader", () => ({ ProjectTabs: () => null }));

test("a direct link without an Intake host keeps the ordinary and restricted fallback pages", () => {
  const direct = (view: React.ReactNode) => renderToStaticMarkup(
    <MemoryRouter initialEntries={["/p/design/intake/inbox"]}>{view}</MemoryRouter>,
  );
  expect(direct(<IntakePage />)).toContain('data-testid="page-notfound"');
  expect(direct(<RestrictedRequests navigate={() => {}} signOut={() => {}} fallback="restricted" />)).toBe("restricted");
});

function PersonalPage() {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  return <>
    <output>{pathname}</output>
    <RestrictedRequests navigate={navigate} signOut={() => {}} fallback="restricted" />
  </>;
}

function personal(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity, refetchOnMount: false } } });
  const principal = { kind: "user", id: "reader", restricted: true, role: "member", isOwner: false };
  client.setQueryData(keys.me, { principal });
  const projects = ["design", "support"].map((slug) => ({
    slug, name: slug.toUpperCase(), projectId: slug, pages: ["requests"], canSubmit: true,
  }));
  client.setQueryData(["intake-navigation", principal.id, true, "member", false], {
    personId: principal.id, restricted: true, projects,
  });
  for (const { projectId } of projects) {
    const identity = JSON.stringify([principal.id, projectId, { name: "requests" }]);
    client.setQueryData(["intake", identity], { name: "requests", rows: [] });
  }
  return render(
    <QueryClientProvider client={client}><SessionProvider>
      <DirectoryProvider send={() => { throw new Error("Unexpected request"); }}>
        <MemoryRouter initialEntries={[path]}><PersonalPage /></MemoryRouter>
      </DirectoryProvider>
    </SessionProvider></QueryClientProvider>,
  );
}

test.each([
  "/p/former/intake/requests",
  "/p/former/intake/requests/extra/more",
  "/p/support/intake/requests/extra",
  "/p/support/intake/inbox",
])("personal link %s requires an explicit project choice before submitting", (path) => {
  const view = personal(path);
  const project = view.getByLabelText("Project");
  expect(project).toHaveValue("");
  expect(view.queryByText("Submit request")).toBeNull();
  expect(view.getByText("Intake is unavailable for this project.")).toBeInTheDocument();
  expect(view.getByText("Sign out")).toBeInTheDocument();
  fireEvent.change(project, { target: { value: "support" } });
  expect(view.getByText("/p/support/intake/requests")).toBeInTheDocument();
  expect(project).toHaveValue("support");
  expect(view.getByText("Submit request")).toBeEnabled();
});

test("personal entry pins the default project in the link before showing the form", () => {
  const view = personal("/");
  expect(view.getByText("/p/design/intake/requests")).toBeInTheDocument();
  expect(view.getByLabelText("Project")).toHaveValue("design");
  expect(view.getByText("Submit request")).toBeEnabled();
});

function Tabs() {
  return <output>{useDirectory()?.projects.map((project) => project.name).join(" ")}</output>;
}

test.each([["a server that answers too late", 503, "DESIGN"], ["a refusal", 403, ""]])("%s decides what stays of the tabs", async (_, status, shown) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const principal = { kind: "user", id: "reader", restricted: false, role: "member", isOwner: false };
  client.setQueryData(keys.me, { principal });
  client.setQueryDefaults(keys.me, { staleTime: Infinity });
  const project = { slug: "design", name: "DESIGN", projectId: "design", pages: ["inbox"], active: true, reviewTargets: [], destinations: [] };
  let answer = () => Promise.resolve({ personId: "reader", restricted: false, projects: [project], notices: [] } as unknown);
  const view = render(
    <QueryClientProvider client={client}><SessionProvider>
      <DirectoryProvider send={(() => answer()) as never}><Tabs /></DirectoryProvider>
    </SessionProvider></QueryClientProvider>,
  );
  expect(await view.findByText("DESIGN")).toBeInTheDocument();
  answer = () => Promise.reject(new ApiError(status, status === 403 ? "forbidden" : "unavailable", "No"));
  await act(async () => { await client.refetchQueries({ queryKey: ["intake-navigation"] }); await new Promise((done) => setTimeout(done)); });
  expect(client.getQueryCache().find({ queryKey: ["intake-navigation"], exact: false })?.state.status).toBe("error");
  expect(view.container.textContent).toBe(shown);
});

test("after their own yes the second person sees at once that it arrived: the proposal and its number are gone, the words stay", async () => {
  const client = new QueryClient();
  const principal = { kind: "user", id: "sam", restricted: false, role: "member", isOwner: false };
  client.setQueryData(keys.me, { principal });
  const scope = { projectId: "p1", requestId: "R1", revision: 2, promptRevision: 1, policyRevision: 1 };
  let open = true;
  const send = vi.fn((method: string, url: string) => {
    if (method === "POST") { open = false; return Promise.resolve(3); }
    if (url.endsWith("/api/intake")) return Promise.resolve({ personId: "sam", restricted: false, notices: [], projects: open ? [{
      projectId: "p1", active: true, slug: "design", name: "Design", pages: [], reviewTargets: ["R1"], reviewKeys: { R1: "DE-6" }, waiting: 1, classes: {},
      canSubmit: false, canReply: false, canClassify: false, canDecline: false, destinations: [] }] : [] });
    return Promise.resolve({ scope, key: "DE-6", title: "Labels", body: "Text", files: [], messages: [], hasNotes: false, author: "Mira", before: ["money"], after: ["copy"], reason: "Only words" });
  });
  const view = render(<QueryClientProvider client={client}><SessionProvider><DirectoryProvider send={send as never}>
    <MemoryRouter initialEntries={["/p/design/intake/review/R1"]}><IntakePage /></MemoryRouter>
  </DirectoryProvider></SessionProvider></QueryClientProvider>);
  fireEvent.click(await view.findByText("Confirm correction"));
  await vi.waitFor(() => expect(view.queryByText("Review DE-6")).toBeNull());
  expect(view.getByText("Correction confirmed")).toBeInTheDocument();
  expect(view.queryByText(/There is no proposal/)).toBeNull();
});
