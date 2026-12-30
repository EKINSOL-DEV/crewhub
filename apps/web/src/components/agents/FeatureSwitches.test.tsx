/* While the project roles are on, or nobody can read whether they are, the card shows the setting as it is stored and says that it does not count now. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { GlobalFeatureResponse } from "../../api/types";

const get = vi.fn();
const put = vi.fn();
const toast = vi.fn();
let who = { isOwner: true, isAdmin: true };
vi.mock("../../api/client", async (orig) => ({ ...((await orig()) as object), api: { get: (url: string) => get(url), put: (url: string, body: unknown) => put(url, body) } }));
vi.mock("../Toast", () => ({ useToast: () => ({ toast }) }));
vi.mock("../../state/session", () => ({ useSession: () => who }));
vi.mock("../../api/agents", () => ({ useAgents: () => ({ data: { agents: [] } }) }));
vi.mock("../../api/assistant", () => ({ useAssistant: () => ({ data: undefined }), usePutAssistant: () => ({}) }));
vi.mock("./BoundaryOnDialog", () => ({ BoundaryOnDialog: ({ held }: { held: string }) => <p>{`dialog ${held}`}</p> }));

import SettingsFeaturesPage from "../../pages/SettingsFeatures";
import { FeatureSwitches } from "./FeatureSwitches";

afterEach(() => { cleanup(); vi.resetAllMocks(); who = { isOwner: true, isAdmin: true }; });
const answer = (value: string, held: GlobalFeatureResponse["held"]): GlobalFeatureResponse => ({ held, feature: { key: "agent_write_boundary", label: "", type: "enum", value, default: "log", options: ["off", "log", "on"], revision: 2, updatedAt: null, updatedBy: null } });
const show = (value: string, held: GlobalFeatureResponse["held"]) => {
  get.mockImplementation((url: string) => (url.endsWith("agent_write_boundary") ? Promise.resolve(answer(value, held)) : new Promise(() => undefined)));
  render(<QueryClientProvider client={new QueryClient()}><FeatureSwitches /></QueryClientProvider>);
  return screen.findByRole<HTMLSelectElement>("combobox", { name: "Agent write boundary" });
};
const ON = /^Because the project roles are on, an agent that writes outside its projects is refused now, except where somebody let it in\. This setting does not count while they are on: the boundary then works as On\.$/;

it("shows the stored setting, says why it does not count, and promises nothing when it is changed", async () => {
  const field = await show("log", "roles");
  expect(await screen.findByText(ON)).toBeInTheDocument();
  expect(field.value).toBe("log");
  fireEvent.click(screen.getByRole("button", { name: "Show what it refused" }));
  expect(screen.getByText("dialog roles")).toBeInTheDocument();
  put.mockResolvedValue(answer("off", "roles"));
  fireEvent.change(field, { target: { value: "off" } });
  expect(screen.getByText(/This only saves the setting and changes nothing now\. Because the project roles are on/)).toBeInTheDocument();
  expect(screen.queryByText(/nothing is refused\./)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Confirm", hidden: true }));
  await waitFor(() => expect(toast).toHaveBeenCalledWith("Saved: Off. It does not count now."));
  expect(screen.getByText(ON)).toBeInTheDocument(); /* also after the save */
});

it("says it too when nobody can read whether the roles are on, and nothing of it while they are off", async () => {
  await show("log", "unreadable");
  expect(await screen.findByText(/cannot read whether the project roles are on/)).toBeInTheDocument();
  cleanup();
  const field = await show("log", null);
  await waitFor(() => expect(field).toBeEnabled());
  expect(screen.queryByText(/project roles/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Show what it refused" })).toBeNull();
});

it("is never shown to an ordinary member: not the page, and not the setting in the card", () => {
  who = { isOwner: false, isAdmin: false };
  const client = new QueryClient();
  client.setQueryData(["features", "global", "bubbles"], null);
  get.mockImplementation(() => new Promise(() => undefined));
  const page = render(<QueryClientProvider client={client}><SettingsFeaturesPage /></QueryClientProvider>);
  expect(screen.queryByTestId("settings-features-card")).toBeNull();
  page.unmount();
  render(<QueryClientProvider client={client}><FeatureSwitches /></QueryClientProvider>);
  expect(screen.getByTestId("settings-features-card")).toBeInTheDocument();
  expect(screen.queryByText("Agent write boundary")).toBeNull();
});
