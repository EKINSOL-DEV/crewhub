import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render } from "@testing-library/react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { expect, test } from "vitest";
import { keys } from "../api/keys";
import { SessionProvider } from "../state/session";
import { ApiError } from "../api/client";
import { DirectoryProvider, useDirectory } from "./Directory";
import { IntakePage, RestrictedRequests } from "./IntakePage";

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
