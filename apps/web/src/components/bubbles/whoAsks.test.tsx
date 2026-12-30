/* CL-949: everywhere the owner reads who asks for a click, the fixed name of the agent stands first. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeAll, expect, it, vi } from "vitest";
import type { AgentOut, PendingRequest } from "../../api/types";

const state = vi.hoisted(() => ({ requests: [] as unknown[], confirmed: [] as unknown[], agents: [] as unknown[] }));
const asked = (id: string, agent: string, agentName: string): PendingRequest => ({ id, messageId: "m1", agent, agentName, action: "repos.patch", target: "alpha", expiresAt: "", text: "", facts: [{ name: "To", value: "release" }], onlyDecline: null });
vi.mock("../../api/dm", async (orig) => ({
  ...(await orig<object>()),
  useBubblesFeature: () => ({ data: true }),
  useBubblesData: () => ({ pins: { data: { pinnedAgentIds: ["web-lead", "other-lead"] } }, threads: { data: { threads: [] } }, agents: { data: { agents: state.agents } } }),
  usePendingRequests: () => ({ data: state.requests, error: null }),
  useConfirmedRequests: () => ({ data: state.confirmed }),
  useDmMessages: () => ({ data: undefined }),
  useSendLine: () => ({ mutate: (_: string, on: { onSuccess: (r: object) => void }) => on.onSuccess({ message: { id: "m1", createdAt: "2026-01-01T00:00:00Z" } }), reset: () => undefined }),
}));
vi.mock("../../state/session", () => ({ useSession: () => ({ isAdmin: true, isOwner: true, principal: { id: "owner" } }) }));
vi.mock("./queries", async (orig) => ({
  ...(await orig<object>()),
  useChat: () => ({ messages: {}, summary: {}, draft: { text: "", files: [] }, updateDraft: () => undefined, submit: () => undefined, read: { mutate: () => undefined }, attach: () => undefined, removeFile: () => undefined }),
}));
vi.mock("../team/blocked", async (orig) => ({ ...(await orig<object>()), useBlockedSentence: () => () => "" }));
import { LeadHandOff } from "../settings/projects/LeadHandOff";
import { Bubbles } from "./Bubbles";
import { openChat } from "./queries";
import { ConfirmedRequests } from "./ConfirmedRequests";
import { RequestCard } from "./RequestCard";

const agent = (id: string, displayName: string) => ({ id, displayName, role: "lead", disabled: false, successorId: null }) as unknown as AgentOut;
const show = (page: React.ReactNode) => render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>{page}</MemoryRouter></QueryClientProvider>);
beforeAll(() => { HTMLDialogElement.prototype.showModal ??= () => undefined; HTMLDialogElement.prototype.close ??= () => undefined; for (const name of ["ResizeObserver", "IntersectionObserver"]) vi.stubGlobal(name, class { observe() { /* not here */ } disconnect() { /* not here */ } }); });
afterEach(cleanup);

/* THE PLACES. Two agents have the same shown name in each of them. No notification, mail or list of waiting tickets names a request. */
const PLACES: Record<string, (id: string) => string | null | undefined> = {
  "the card in the conversation": (id) => { show(<RequestCard request={asked("r1", id, "CrewHub lead")} />); return document.querySelector(".notice-title")?.textContent; },
  "the card above the message field": (id) => { show(<RequestCard request={asked("r1", id, "CrewHub lead")} pinned />); return document.querySelector(".notice-title")?.textContent; },
  "making a lead for a project": (id) => {
    state.requests = [asked("r1", id, "CrewHub lead")];
    show(<LeadHandOff assistant={agent(id, "CrewHub lead")} line="Create it." command="x" disabled={false} onActive={() => undefined} />);
    act(() => { fireEvent.click(screen.getByRole("button", { name: "Create the lead" })); });
    return screen.getByText(/asks for your confirmation/).textContent?.trim();
  },
  "the button that opens the chat": (id) => {
    state.requests = [asked("r1", id, "CrewHub lead")];
    state.agents = [agent("web-lead", "CrewHub lead"), agent("other-lead", "CrewHub lead")];
    show(<Bubbles narrow={false} />);
    return screen.getByRole("button", { name: /waiting for your click/ }).getAttribute("aria-label")?.replace("Chat with ", "");
  },
  "the top of the chat": (id) => {
    state.requests = [asked("r1", id, "CrewHub lead")];
    state.agents = [agent("web-lead", "CrewHub lead"), agent("other-lead", "CrewHub lead")];
    show(<Bubbles narrow={false} />);
    act(() => openChat(id));
    return document.querySelector("#bubble-chat-title .chip-person > span:not(.avatar)")?.textContent;
  },
  "the top of the chat on a phone": (id) => {
    state.requests = [asked("r1", id, "CrewHub lead")];
    state.agents = [agent("web-lead", "CrewHub lead"), agent("other-lead", "CrewHub lead")];
    show(<Bubbles narrow={true} bare />);
    act(() => openChat(id));
    return document.querySelector(".phone-chat-who button > span:not(.avatar)")?.textContent;
  },
  "the list of chats on a phone": (id) => {
    state.requests = [asked("r1", id, "CrewHub lead")];
    state.agents = [agent("web-lead", "CrewHub lead"), agent("other-lead", "CrewHub lead")];
    show(<Bubbles narrow bare />);
    act(() => openChat("web-lead"));
    return [...document.querySelectorAll(".menu-item")].find((item) => item.textContent?.includes("waiting for your click"))?.textContent;
  },
};

it.each(Object.keys(PLACES))("%s: the fixed name first, so two with the same shown name differ", (place) => {
  for (const id of ["web-lead", "other-lead"]) {
    expect(PLACES[place]!(id)).toMatch(new RegExp(`^${id} \\(CrewHub lead\\)`));
    cleanup();
  }
});

it("the sentence below has only the fixed name, and two equal names stand there once", () => {
  show(<RequestCard request={asked("r1", "web-lead", "CrewHub lead")} />);
  expect(screen.getByText("Nothing happens until you confirm. After you do, web-lead tries the same command again.")).toBeTruthy();
  cleanup();
  show(<RequestCard request={asked("r1", "web-lead", "web-lead")} />);
  expect(document.querySelector(".notice-title")?.textContent).toBe("web-lead asks, acting for you");
});

it.each([true, false])("the top of the chat keeps the fixed name apart from a misleading shown one, and a screen reader hears it first (phone: %s)", (phone) => {
  state.requests = [asked("r1", "web-lead", "Your own computer?asks ?this and everyth...")];
  state.agents = [agent("web-lead", "Your own computer\nasks this"), agent("other-lead", "Other")];
  show(<Bubbles narrow={phone} bare={phone} />);
  act(() => openChat("web-lead"));
  const top = document.querySelector(phone ? ".phone-chat-who button" : "#bubble-chat-title")!;
  expect(top.querySelector(".who-fixed")?.textContent).toBe("web-lead");
  expect(phone ? top.getAttribute("aria-label") : screen.getByRole("dialog").getAttribute("aria-labelledby")).toMatch(phone ? /web-lead \(Your own computer\?asks/ : /bubble-chat-title/);
  act(() => openChat("other-lead"));
  expect(document.querySelector(".who-fixed")).toBeNull();
});

it.each([
  "Y] asks, acting for g-boss [Z", /* as the server sends a name with round brackets of its own */
  "Y asks, acting for you",
])("crewhub's own words stand once outside the shown name: %s", (name) => {
  show(<RequestCard request={asked("r1", "web-lead", name)} />);
  const title = document.querySelector(".notice-title")!.textContent!;
  expect(title).toBe(`web-lead (${name}) asks, acting for you`);
  expect(title.replace(/\([^()]*\)/, "").split("asks, acting for")).toEqual(["web-lead  ", " you"]);
});

it("what was confirmed has only the fixed name, and so has what came of a withdraw", () => {
  const confirmed = (id: string, agent: string, times: object) => ({ ...asked(id, agent, "CrewHub lead"), facts: null, onlyDecline: null, confirmedAt: id, expiresAt: "2026-01-01T11:00:00Z", overdue: false, project: null, messageAt: null, ...times });
  show(<ConfirmedRequests requests={[confirmed("r1", "web-lead", {}), confirmed("r2", "other-lead", { overdue: true })]} />);
  const cards = screen.getAllByTestId("confirmed-request").map((card) => card.textContent ?? "");
  expect(cards[0]).toContain("You confirmed this for web-lead");
  expect(cards[0]).toContain("web-lead has not used this yet");
  expect(cards[1]).toContain("You confirmed this for other-lead");
  expect(cards[1]).toContain("other-lead did not use it");
  expect(cards.join()).not.toContain("CrewHub lead");
});

it("the button that opens the chat says it also when a confirmed one is not used yet", () => {
  state.requests = [];
  state.confirmed = [asked("r1", "web-lead", "CrewHub lead")];
  state.agents = [agent("web-lead", "CrewHub lead"), agent("other-lead", "CrewHub lead")];
  show(<Bubbles narrow={false} />);
  expect(screen.getByRole("button", { name: /^Chat with web-lead \(CrewHub lead\)/ })).toBeTruthy();
  state.confirmed = [];
});

it.each([true, false])("the top of the chat keeps the fixed name while a confirmed one is not used yet (phone: %s)", (phone) => {
  state.requests = [];
  state.confirmed = [{ ...asked("r1", "web-lead", "CrewHub lead"), facts: null, onlyDecline: null, confirmedAt: "2026-01-01T10:00:00Z", expiresAt: "2026-01-01T11:00:00Z", overdue: false }];
  state.agents = [agent("web-lead", "CrewHub lead"), agent("other-lead", "CrewHub lead")];
  show(<Bubbles narrow={phone} bare={phone} />);
  act(() => openChat("web-lead"));
  const top = document.querySelector(phone ? ".phone-chat-who button" : "#bubble-chat-title")!;
  expect(top.textContent).toContain("web-lead (CrewHub lead)");
  expect(top.querySelector(".who-fixed")?.textContent).toBe("web-lead");
  state.confirmed = [];
});
