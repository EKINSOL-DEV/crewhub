import { render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import type { Ticket } from "../../api/types";
import { StatusMenu } from "./TicketActions";

const quick = vi.fn();
const edit = vi.fn();
let choose: (value: string) => void = () => undefined;
vi.mock("../../i18n", () => ({ useT: () => ({ t: (key: string) => key }) }));
vi.mock("../../state/session", () => ({ useSession: () => ({ principal: { kind: "user" } }) }));
vi.mock("./actions", () => ({ useTicketActions: () => ({ setStatus: quick }), useTicketBusy: () => false }));
vi.mock("./ticketEdits", () => ({ useTicketEdits: () => ({ busy: false, setStatus: edit }) }));
vi.mock("./RejectDialog", () => ({ useRejectDialog: () => ({ ask: vi.fn(), dialog: null }) }));
vi.mock("../deploy/ReadyButton", () => ({ ReadyButton: () => null }));
vi.mock("./pluginStatus", async (real) => ({ ...(await real<object>()), usePluginWords: () => [{ id: "demo:paid", title: "Paid", on: "done", color: "mist" }] }));
vi.mock("./PropMenu", () => ({ PropMenu: ({ onSelect, items }: { onSelect: (v: string) => void; items: { text: string }[] }) => { choose = onSelect; return <p>{items.map((i) => i.text).join(" ")}</p>; } }));

beforeEach(() => vi.clearAllMocks());

it("a word on Done says plain Done out loud for a rejected ticket", () => {
  render(<StatusMenu ticketRef="CD-1" ticket={{ id: "t", key: "CD-1", status: "done", resolution: "rejected", project: { slug: "p" } } as Ticket} />);
  expect(screen.getByText(/Paid/)).toBeTruthy();
  choose("demo:paid");
  expect(quick).toHaveBeenCalledWith(expect.objectContaining({ id: "t" }), "done", "demo:paid");
  expect(edit).not.toHaveBeenCalled();
});
