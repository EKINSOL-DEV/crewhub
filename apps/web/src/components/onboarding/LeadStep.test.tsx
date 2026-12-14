/* CL-729: the assistant step's "No team status yet?" toggle: one status command and a "Go on anyway" button that still sends the owner's word (`unitsConfirmed: true`). */
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const mutate = vi.fn();
vi.mock("../../state/session", () => ({ useSession: () => ({ isOwner: true, isDesktop: false }) }));
vi.mock("../../api/setup", () => ({ useSetupStatus: () => ({ data: { leadChosen: true } }), useSetupLead: () => ({ mutate: vi.fn(), isPending: false }) }));
vi.mock("../../api/onboarding", () => ({ useOnboarding: () => ({ data: { steps: [{ step: "tools", facts: { ready: true } }] } }), useOpenDispatch: () => ({ mutate, isPending: false }) }));
vi.mock("./leadFacts", async (orig) => ({ ...(await orig<object>()), useLeadFacts: () => ({ lead: { id: "boss", lastSeenAt: new Date().toISOString(), lane: null }, postmanInSameSpace: false, noProbe: false }) }));
vi.mock("../team/blocked", () => ({ POSTMAN: "postman", useBlockedSentence: () => () => null }));
vi.mock("../placement/Pickers", () => ({ sessionOf: () => "", sessionProblem: () => null, SessionPicker: () => null, useRunningSessions: () => ({ data: [] }) }));
vi.mock("../agents/LeadStart", () => ({ LeadStartAgain: () => null }));
vi.mock("./AssistantDesktop", () => ({ AssistantDesktop: () => null }));
vi.mock("../../mobile/flow", () => ({ CommandOnly: ({ children }: { children: unknown }) => <>{children as never}</>, CommandsOnComputer: () => null, ComputerOnly: ({ children }: { children: unknown }) => <>{children as never}</> }));

import { LeadStep } from "./LeadStep";

afterEach(() => { cleanup(); vi.clearAllMocks(); });
const step = { step: "lead", state: "pending", facts: { ready: false, missing: ["no_snapshot"] } } as never;

it("the toggle shows the status command, not two systemctl lines, and the button still sends the owner's word", () => {
  render(<LeadStep step={step} />);
  fireEvent.click(screen.getByRole("button", { name: "No team status yet?" }));
  const body = screen.getByTestId("lead-dispatch");
  expect(body).toHaveTextContent("crewhub service status");
  expect(body).not.toHaveTextContent("systemctl");
  expect(body).toHaveTextContent('Look at the line that starts with "team probe:"'); // CL-736: the status command now has the probe's own line
  expect(body).toHaveTextContent("without the team status check");
  fireEvent.click(screen.getByRole("button", { name: "Go on anyway" }));
  expect(mutate).toHaveBeenCalledWith(true, expect.anything());
});
