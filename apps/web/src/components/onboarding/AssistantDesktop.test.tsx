/* CL-350 S2 (CL-399): the desktop app's 'Start my assistant'. The plan card shows what the server will run, the click carries its digest and the owner's three choices, the run comes back as one
   sentence per fixed word, the trust step is a button (never typed for the person), and the terminal commands stay behind "Show me how". */
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";

const startAssistant = vi.fn();
const openTrust = vi.fn();
const state: { data: unknown } = { data: undefined };
const opened: { data: { mode: "running" | "plain" } | undefined } = { data: undefined };
const plan = { name: "crewhub-lead", session: "work", folder: "~/crewhub-assistant", digest: "a".repeat(64) };
const out = (run: object) => ({ v: 1, plan, kinds: ["claude", "codex", "opencode"], run: { state: "idle", answer: null, steps: [], startedAt: null, ...run } });
vi.mock("../../api/desktopAssistant", async (original) => ({
  ...(await original<typeof import("../../api/desktopAssistant")>()),
  useDesktopAssistant: () => ({ data: state.data, isError: false }),
  useStartAssistant: () => ({ mutate: startAssistant, isPending: false }),
  useTrustCard: () => ({ data: { v: 1, agent: "crewhub-lead", program: "claude", digest: "b".repeat(64), line: "cd '/Users/me/crewhub-assistant' && claude" } }),
  useOpenTrustTerminal: () => ({ mutate: openTrust, isPending: false, isSuccess: opened.data !== undefined, isError: false, data: opened.data }),
}));
vi.mock("../../api/models", () => ({ useModelsFailed: () => false, useModels: () => [{ kind: "claude", model: "opus", label: "Opus", efforts: ["low", "medium", "high"] }] }));
vi.mock("../../api/tools", () => ({ useTools: () => ({ data: undefined }) }));

import { AssistantDesktop } from "./AssistantDesktop";

afterEach(() => { cleanup(); vi.clearAllMocks(); opened.data = undefined; });
const show = () => render(<AssistantDesktop setupCommand="crewhub setup" trustCommand="cd ~/crewhub-assistant && claude" />);

it("with no assistant named it asks for the name first and offers no start", () => {
  state.data = { v: 1, plan: null, kinds: ["claude"], run: { state: "idle", answer: null, steps: [], startedAt: null } };
  show();
  expect(screen.getByTestId("assistant-noplan")).toBeInTheDocument();
  expect(screen.queryByTestId("assistant-start")).toBeNull();
});

it("shows the plan, sends the digest with the three choices, and tells a stale plan in words", async () => {
  state.data = out({});
  show();
  const card = screen.getByTestId("assistant-plan");
  expect(card).toHaveTextContent("crewhub-lead");
  expect(card).toHaveTextContent("work");
  expect(card).toHaveTextContent("~/crewhub-assistant");
  startAssistant.mockImplementation((_b: unknown, o: { onError: (e: unknown) => void }) => o.onError(new ApiError(409, "stale" as never, "changed", null)));
  await userEvent.click(screen.getByTestId("assistant-start"));
  expect(startAssistant.mock.calls[0][0]).toEqual({ kind: "claude", model: "opus", effort: "medium", planDigest: plan.digest });
  expect(screen.getByTestId("assistant-refused")).toHaveTextContent("The plan changed since you looked at it");
});

it("a finished run is one sentence per fixed word; an untrusted folder is a button, and the terminal commands wait behind Show me how", async () => {
  state.data = out({ state: "finished", answer: "folder_untrusted", steps: [{ step: "doctor", answer: "ok" }, { step: "assistant", answer: "folder_untrusted" }] });
  show();
  const steps = screen.getByTestId("assistant-steps");
  expect(steps).toHaveTextContent("This Mac: is ready.");
  expect(steps).toHaveTextContent("Your assistant: needs your permission for its folder (below). Nothing was started.");
  expect(screen.getByTestId("assistant-trust")).not.toHaveTextContent("cd '/Users/me/crewhub-assistant' && claude"); // nothing to paste before the click
  await userEvent.click(screen.getByTestId("assistant-trust-open"));
  expect(openTrust.mock.calls[0][0]).toEqual({ agent: "crewhub-lead", digest: "b".repeat(64) }); // the name and the digest of the card shown: the server reads the folder from the lane
  expect(screen.queryByTestId("assistant-how-body")).toBeNull(); // the copy fields stay behind the toggle
  await userEvent.click(screen.getByTestId("assistant-how"));
  expect(screen.getByTestId("assistant-how-body")).toHaveTextContent("crewhub setup");
});

it("while a run goes on the button is busy and cannot be pressed twice; an interrupted run says so", async () => {
  state.data = out({ state: "running", startedAt: 1_760_000_000 });
  show();
  expect(screen.getByTestId("assistant-start")).toBeDisabled();
  cleanup();
  state.data = out({ state: "unknown", answer: "unknown" });
  show();
  expect(screen.getByTestId("assistant-run")).toHaveTextContent("The last start did not finish");
});

it("when Terminal opened with the program already running the paste line is NOT shown; only the plain window shows it", () => {
  state.data = out({ state: "finished", answer: "folder_untrusted", steps: [{ step: "assistant", answer: "folder_untrusted" }] });
  opened.data = { mode: "running" };
  show();
  const trust = screen.getByTestId("assistant-trust");
  expect(trust).not.toHaveTextContent("cd '/Users/me/crewhub-assistant' && claude");
  expect(screen.getByTestId("assistant-trust-opened")).toHaveTextContent("already running");
  expect(screen.getByTestId("assistant-trust-opened")).not.toHaveTextContent("Paste");
  cleanup();
  opened.data = { mode: "plain" };
  show();
  expect(screen.getByTestId("assistant-trust")).toHaveTextContent("cd '/Users/me/crewhub-assistant' && claude");
  expect(screen.getByTestId("assistant-trust-opened")).toHaveTextContent("Paste the line");
});
