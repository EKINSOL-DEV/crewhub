/* CL-416: the notice shows while the postman is not running and goes away by itself when it runs; nothing is said while nothing is known. */
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const state = { data: { state: "gone", since: null } as { state: string; since: string | null } | undefined, owner: false, desktop: false };
const setup = { state: "skipped", missing: ["lead_not_started", "dispatch_gated"] };
const onboarding = vi.fn((_enabled: boolean) => ({ data: { steps: [{ step: "lead", state: setup.state, facts: { missing: setup.missing } }] } }));
vi.mock("../api/notices", () => ({ usePostman: () => ({ data: state.data }) }));
vi.mock("../api/onboarding", () => ({ useOnboarding: (enabled: boolean) => onboarding(enabled) }));
vi.mock("../state/session", () => ({ useSession: () => ({ isOwner: state.owner, isAdmin: state.owner, isDesktop: state.desktop }) }));
vi.mock("../api/session", () => ({ useAuthed: () => true }));
vi.mock("../i18n", async () => {
  const dict = (await import("../i18n/en/team")).default as Record<string, string>;
  return { useT: () => ({ t: (k: string) => dict[k] ?? k }) };
});
vi.mock("./primitives", async () => {
  const React = await import("react");
  const Card = Object.assign(({ children, ...p }: { children: React.ReactNode }) => React.createElement("div", p, children), { Body: ({ children }: { children: React.ReactNode }) => React.createElement("div", null, children) });
  return { Card, Button: ({ children, to }: { children: React.ReactNode; to: string }) => React.createElement("a", { href: to }, children) };
});
vi.mock("./Icon", () => ({ Icon: () => null }));

import { PostmanNotice } from "./PostmanNotice";

afterEach(() => {
  cleanup();
  state.owner = state.desktop = false;
  setup.missing = ["lead_not_started", "dispatch_gated"];
});

it("explains an intentional skip without concealing an outage or asking for admin data as a member", () => {
  state.owner = true;
  state.data = { state: "no_lane", since: null };
  const { rerender } = render(<PostmanNotice />);
  expect(onboarding).toHaveBeenLastCalledWith(true);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent(/agents won’t receive tickets or messages/);
  expect(screen.getByRole("link", { name: "Resume assistant setup" })).toHaveAttribute("href", "/onboarding?step=lead");
  state.data.state = "gone";
  rerender(<PostmanNotice />);
  expect(screen.getByRole("alert")).toBeInTheDocument();
  expect(onboarding).toHaveBeenLastCalledWith(false);
  state.data.state = "no_lane";
  setup.missing = ["dispatch_gated"];
  rerender(<PostmanNotice />);
  expect(screen.getByRole("alert")).toBeInTheDocument();
  setup.missing = ["no_inbox_lead"];
  state.owner = false;
  rerender(<PostmanNotice />);
  expect(onboarding).toHaveBeenLastCalledWith(false);
  expect(screen.getByRole("alert")).toBeInTheDocument();
});

it("shows while the postman is not running, says why and the one road, and goes when it runs", () => {
  state.data = { state: "gone", since: null };
  const { rerender } = render(<PostmanNotice />);
  const notice = screen.getByTestId("postman-notice");
  expect(notice).toHaveTextContent("Message delivery is not running. New tickets and messages do not reach your agents.");
  expect(notice).toHaveTextContent("Ask the owner to start it again."); // a member: the owner has the road
  state.owner = true;
  rerender(<PostmanNotice />);
  expect(screen.getByTestId("postman-notice")).toHaveTextContent("Run \"crewhub setup\"");
  state.desktop = true;
  rerender(<PostmanNotice />);
  expect(screen.getByTestId("postman-notice")).toHaveTextContent("Start my assistant");
  state.data = { state: "needs_login", since: null }; // a start does not fix a login: no road is offered
  rerender(<PostmanNotice />);
  expect(screen.getByTestId("postman-notice")).not.toHaveTextContent("Start my assistant");
  state.data = { state: "running", since: null };
  rerender(<PostmanNotice />);
  expect(screen.queryByTestId("postman-notice")).toBeNull(); // it runs: the notice goes by itself
  state.data = { state: "unknown", since: null };
  rerender(<PostmanNotice />);
  expect(screen.queryByTestId("postman-notice")).toBeNull(); // nothing known: nothing said
});
