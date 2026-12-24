import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render } from "@testing-library/react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { keys } from "../api/keys";
import { pluginKeys } from "../api/plugins";
import type { PluginReviewOut, PluginScopeOut } from "../api/types";
import { ToastProvider } from "../components/Toast";
import SettingsPluginsPage from "../pages/SettingsPlugins";
import { filterFor, invalidationsFor } from "../state/events";
import { SessionProvider } from "../state/session";
import { PluginReview, PluginReviews } from "./PluginReviews";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const project = { slug: "demo", name: "Design" };
const other = { slug: "studio", name: project.name };
const scope: PluginScopeOut = {
  title: "Check labels",
  version: "2.0.0",
  permissions: [{action: "ticket.create", status: "review", guards: ["check_label"], required: ["check_label"]}],
  beforeDisable: "finish_work",
  prerequisites: { labels: ">=1.0.0" },
  hooksRange: ">=2.0.0",
  hosts: [],
  secretNames: [],
  installationWide: [],
};
const row: PluginReviewOut = {
  pluginId: "label-checks", channel: "stable", revision: 3, comparison: "a".repeat(64),
  requested: scope, approved: scope, state: "consent", actions: ["revoke"], chooseAgain: false,
};

function markup(review: PluginReviewOut) {
  return renderToStaticMarkup(<PluginReview row={review} project={project} busy={false} onDecision={vi.fn()} />);
}

describe("project plugin permissions", () => {
  it("says at an approval that comes back what requesters see after it", () => {
    const said = "requesters see only the outcome, until somebody with the role project admin";
    expect(markup({ ...row, chooseAgain: true })).toContain(said);
    expect(markup(row)).not.toContain(said);
  });

  it("shows owner opt-in only as a separate choice for the selected project and channel", () => {
    const admin = markup(row);
    expect(admin).toContain("label-checks · stable · Design (demo)");
    expect(admin).toContain("Revoke access");
    expect(admin).not.toContain("Allow blocking checks");
    expect(admin).toContain("finish_work");
    expect(admin).toContain("check_label");
    const owner = markup({ ...row, actions: ["opt_in", "revoke"] });
    expect(owner).toContain("Allow blocking checks");
    expect(owner).not.toContain("Approve access");
  });

  it("keeps the approved scope visible when a prerequisite disappears", () => {
    const changed = markup({ ...row, requested: { ...scope, prerequisites: {} }, state: "stale", actions: ["approve", "revoke"] });
    expect(changed).toContain("Previously approved access");
    expect(changed).toContain("Requires labels");
    expect(changed).toContain("Approve access");
    expect(changed).not.toContain("Allow blocking checks");
  });

  it("keeps older channels revocable without showing an empty permissions card", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    const page = () => renderToStaticMarkup(
      <QueryClientProvider client={client}><SessionProvider><ToastProvider><SettingsPluginsPage /></ToastProvider></SessionProvider></QueryClientProvider>
    );
    client.setQueryData(keys.me, { principal: { kind: "user", role: "admin" } });
    const archived = { slug: "old", name: "Archived", archivedAt: "2025-01-01" };
    client.setQueryData(keys.projects, { projects: [project, other, archived] });
    client.setQueryData(pluginKeys.all, { plugins: [], hasPluginReviews: false });
    expect(page()).not.toContain("Plugin permissions");
    // An uninstalled plugin can still have a receipt in one project.
    client.setQueryData(pluginKeys.all, { plugins: [], hasPluginReviews: true });
    const settings = page();
    expect(settings).toContain("Plugin permissions");
    expect(settings).toContain("Design (demo)");
    expect(settings).toContain("Design (studio)");
    expect(settings).not.toContain("Archived");
    client.setQueryData(keys.me, { principal: { kind: "user", role: "member" } });
    expect(page()).not.toContain("Plugin permissions");
    client.setQueryData(keys.me, { principal: { kind: "user", role: "admin" } });
    client.setQueryData(keys.projects, { projects: [archived] });
    expect(page()).not.toContain("Plugin permissions");
    client.setQueryData(keys.projects, { projects: [project] });
    // Another administrator can hide or restore the only project with a receipt.
    client.setQueryData(pluginKeys.reviews(project.slug), { reviews: [row] });
    for (const type of ["project.archived", "project.restored"] as const) {
      client.setQueryData(pluginKeys.all, { plugins: [], hasPluginReviews: type === "project.archived" });
      const changes = invalidationsFor({
        v: 1, type, seq: 1, ts: "2025-01-01", actor: { id: "another", kind: "user" },
        project: { slug: other.slug, key: "DS" }, ticket: null, recipientIds: [], payload: {},
      });
      for (const key of changes) await client.invalidateQueries(filterFor(key));
      expect(client.getQueryState(pluginKeys.all)?.isInvalidated).toBe(true);
      expect(client.getQueryState(pluginKeys.reviews(project.slug))?.isInvalidated).toBe(false);
    }
    client.setQueryData(pluginKeys.all, { plugins: [], hasPluginReviews: true });
    for (const queryKey of [keys.projects, pluginKeys.all]) {
      const cached = client.getQueryData(queryKey);
      await expect(client.fetchQuery({ queryKey, queryFn: () => Promise.reject(new Error()) })).rejects.toThrow();
      const failed = page();
      expect(failed).toContain("Reload");
      expect(failed).not.toContain("Plugin permissions");
      client.setQueryData(queryKey, cached);
      expect(page()).toContain("Plugin permissions");
    }
    client.clear();

    const historical = markup({ ...row, requested: null, state: "historical" });
    expect(historical).toContain("Choose Revoke access");
    expect(historical).toContain(">Revoke access</button>");
    expect(historical).not.toContain("Approve access");
  });

  it("submits only the chosen decision and the reviewed revision and comparison", async () => {
    vi.useFakeTimers();
    const send = vi.fn(async (_url: string, init: RequestInit) =>
      Response.json(init.method === "PUT" ? { revision: 4 } : { reviews: [] }));
    vi.stubGlobal("fetch", send);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
    client.setQueryData(pluginKeys.reviews(project.slug), { reviews: [row] });
    const ui = render(<QueryClientProvider client={client}><ToastProvider>
      <PluginReviews projects={[other, project]} />
    </ToastProvider></QueryClientProvider>);
    fireEvent.change(ui.getByLabelText("Project"), { target: { value: project.slug } });
    fireEvent.click(ui.getByText("Revoke access"));
    expect(ui.getByText(/^Revoke access and/).textContent).toContain("label-checks · stable · Design (demo)");
    expect(send).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent.click(ui.getByText("Confirm · Revoke access"));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(ui.getByText("Permissions updated for label-checks in Design (demo).")).toBeTruthy();
    const [url, init] = send.mock.calls[0];
    expect(url).toBe("/api/projects/demo/plugins/label-checks/access/stable");
    expect(init.method).toBe("PUT");
    expect(JSON.parse(String(init.body))).toEqual({ decision: "revoke", revision: 3, comparison: row.comparison });
  });
});
