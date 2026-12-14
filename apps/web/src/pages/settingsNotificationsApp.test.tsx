/* CL-453 step 1: inside the desktop app the notifications page speaks in app words and offers no browser button; in a browser nothing changed. */
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

const session = { isDesktop: false, isOwner: true, isAdmin: true };
vi.mock("../state/session", () => ({ useSession: () => session }));
vi.mock("../components/Toast", () => ({ useToast: () => ({ toast: vi.fn(), toastError: vi.fn() }) }));
vi.mock("../components/settings/notifications", async (original) => ({
  ...(await original<typeof import("../components/settings/notifications")>()),
  useDndUntil: () => null,
}));
vi.mock("../api/me", async (original) => ({
  ...(await original<typeof import("../api/me")>()),
  useNotificationPrefs: () => ({ data: { types: {}, dndUntil: null }, isError: false }),
  usePatchNotifications: () => ({ mutate: vi.fn() }),
}));
vi.mock("../state/notifier", async (original) => ({ ...(await original<typeof import("../state/notifier")>()), devicePermission: () => "default", deviceSwitchedOff: () => false }));

import { APP_CALLBACK, resetAppBridgeForTest } from "../state/appBridge";
import SettingsSide from "../components/settings/SettingsSide";
import { NOTIFICATIONS_SIDE } from "../components/settings/sideMenus";
import { SettingsAlertsPage, SettingsDndPage, SettingsNotificationsPage } from "./SettingsNotifications";

afterEach(cleanup);
const page = () => render(<MemoryRouter><SettingsNotificationsPage /></MemoryRouter>);
const menu = () => render(<MemoryRouter><SettingsSide defs={NOTIFICATIONS_SIDE} label="settings.side.notificationPages" testId="side" /></MemoryRouter>);

it("in the app: app words, no browser button, no browser-only menu item", () => {
  session.isDesktop = true;
  page();
  expect(screen.getByText("Get a notification while the crewhub window is in the background.")).toBeInTheDocument();
  expect(screen.queryByText("Enable browser notifications")).toBeNull();
  expect(screen.queryByText(/browser/i)).toBeNull();
  cleanup();
  menu();
  expect(screen.queryByText("Browser notifications")).toBeNull();
  expect(screen.queryByText("Troubleshooting")).toBeNull();
  expect(screen.getAllByText("Notifications").length).toBeGreaterThan(0);
});

it("in a browser: the button, the browser words and both menu items are as before", () => {
  session.isDesktop = false;
  page();
  expect(screen.getByText("Enable browser notifications")).toBeInTheDocument();
  expect(screen.getByText(/open in a tab you are not looking at/)).toBeInTheDocument();
  cleanup();
  menu();
  expect(screen.getAllByText("Browser notifications").length).toBeGreaterThan(0);
  expect(screen.getAllByText("Troubleshooting").length).toBeGreaterThan(0);
});

it("the alerts and do-not-disturb hints say 'browser' only in a browser, and the app card says the choices are kept, not that they already apply", () => {
  const both = () => render(<MemoryRouter><SettingsAlertsPage /><SettingsDndPage /></MemoryRouter>);
  session.isDesktop = true;
  both();
  expect(screen.queryByText(/browser/i)).toBeNull();
  cleanup();
  page();
  expect(screen.getByTestId("notify-app")).toHaveTextContent("apply once the app's own notifications come");
  expect(screen.getByTestId("notify-app")).not.toHaveTextContent("already apply");
  cleanup();
  session.isDesktop = false;
  both();
  expect(screen.getByText("These settings follow your account, on every browser.")).toBeInTheDocument();
  expect(screen.getByText("Pauses every notification, on every browser, until it ends.")).toBeInTheDocument();
});


/* CL-453 step 2: what the app card shows for each state the app reports. */
const N = "0123456789abcdef0123456789abcdef";
const tell = (notifications: string) => act(() => void (window as unknown as Record<string, (...a: unknown[]) => void>)[APP_CALLBACK]("state", notifications, N));

it("in the app the card follows the state the app reports: not available, not asked, allowed, quiet, denied; its buttons ask the app", () => {
  const sent: string[] = [];
  resetAppBridgeForTest((url) => sent.push(url));
  session.isDesktop = true;
  page();
  expect(screen.getByTestId("notify-app-state")).toHaveAttribute("data-state", "unavailable");
  tell("not_asked");
  expect(screen.getByTestId("notify-app-state")).toHaveAttribute("data-state", "not_asked");
  fireEvent.click(screen.getByText("Turn on notifications"));
  expect(sent).toEqual([`crewhub-app:ask?n=${N}`]);
  tell("authorized");
  expect(screen.getByTestId("notify-app-state")).toHaveAttribute("data-state", "on");
  expect(screen.queryByText("macOS delivers them quietly, to the Notification Centre.")).toBeNull();
  tell("provisional");
  expect(screen.getByText("macOS delivers them quietly, to the Notification Centre.")).toBeInTheDocument();
  tell("denied");
  expect(screen.getByTestId("notify-app-state")).toHaveAttribute("data-state", "denied");
  expect(screen.getByRole("alert")).toHaveTextContent("System Settings");
  expect(screen.queryByText(/browser/i)).toBeNull();
});
