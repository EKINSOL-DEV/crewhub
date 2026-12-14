/* CL-731: the server wizard's result card ages like the Dashboard card: a start nobody took for two minutes stops saying "Starting..." and says that nobody
   answered, with the command; a fresh request still says "Starting...", and a request held for its clone keeps waiting on purpose. */
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const session = { isDesktop: false, isOwner: true, isAdmin: true };
vi.mock("../../../state/session", () => ({ useSession: () => session }));
let request: Record<string, unknown> | null = null;
vi.mock("../../../api/leadStarts", async (original) => ({
  ...(await original<typeof import("../../../api/leadStarts")>()),
  useLeadStartRequest: () => ({ data: request }),
}));

import agents from "../../../i18n/en/agents";
import wizard from "../../../i18n/en/wizard";
import { WebLeadDone } from "./WebLead";

afterEach(cleanup);
const text = (k: string) => (agents as Record<string, string>)[k] ?? (wizard as Record<string, string>)[k];
const asked = (minutesAgo: number, held: "clone" | null = null) => ({
  id: "ls_1", agent: "gammalead", state: "open", requestedAt: new Date(Date.now() - minutesAgo * 60_000).toISOString(), answeredAt: null, answer: null, held,
});

it("says nobody answered after two minutes, with the command, and still says Starting... before that", () => {
  request = asked(3);
  render(<WebLeadDone lead="gammalead" slug="gamma" repo={false} />);
  expect(screen.getByText(text("agents.leadStart.unanswered"))).toBeInTheDocument();
  expect(screen.getByText(text("wizard.web.notStarted"))).toBeInTheDocument();
  expect(screen.getByTestId("web-lead-unanswered")).toHaveTextContent(text("agents.leadStart.terminal"));
  expect((screen.getByLabelText(text("agents.cli.command")) as HTMLTextAreaElement).value).toBe("crewhub lead start gammalead");
  expect(screen.queryByText(text("agents.leadStart.waiting"))).toBeNull();
  cleanup();

  request = asked(1);
  render(<WebLeadDone lead="gammalead" slug="gamma" repo={false} />);
  expect(screen.getByText(text("agents.leadStart.waiting"))).toBeInTheDocument();
  expect(screen.getByText(text("wizard.web.starting"))).toBeInTheDocument();
  expect(screen.queryByTestId("web-lead-unanswered")).toBeNull();
  cleanup();

  request = asked(30, "clone");
  render(<WebLeadDone lead="gammalead" slug="gamma" repo={false} />);
  expect(screen.getByText(text("wizard.web.held"))).toBeInTheDocument();
  expect(screen.queryByTestId("web-lead-unanswered")).toBeNull();
});
