import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { api } from "../api/client";
import type { Ticket, TicketRequestOut } from "../api/types";
import { RequestCard } from "./RequestCard";

afterEach(() => vi.restoreAllMocks());

const show = (ticket: Partial<Ticket>, answer: TicketRequestOut) => {
  const get = vi.spyOn(api, "get").mockResolvedValue(answer);
  render(<QueryClientProvider client={new QueryClient()}><RequestCard ticket={{ key: "AL-1", parentKey: null, ...ticket } as Ticket} /></QueryClientProvider>);
  return get;
};
const file = { id: "at_1", filename: "screen.png", mime: "image/png", size: 4, url: "/api/tickets/tk_1/request/files/at_1" };
const answer: TicketRequestOut = {
  erase: null, gone: { erased: null, files: [], traces: false, failed: null, stays: { text: false, files: 0, name: false } }, unchanged: true, title: "Totals are cut off",
  messages: [
    { author: "Mira", fromOutside: true, body: "Twice", files: [file], at: "2026-12-01T10:00:00Z" },
    { author: "Jo", fromOutside: false, body: "<b>Which page?</b>", files: [], at: "2026-12-01T11:00:00Z" },
  ],
};

test("the ticket shows who asked what, with the files, and says what came from outside", async () => {
  show({ fromOutside: true }, answer);
  const card = within(await screen.findByRole("region", { name: "The request" }));
  expect(card.getByRole("link", { name: /screen.png/ })).toHaveAttribute("href", file.url);
  expect(card.getByText("<b>Which page?</b>")).toBeInTheDocument();
  expect(card.getAllByText("From outside")).toHaveLength(1);
  expect(card.getByText("Totals are cut off")).toBeInTheDocument(); // the ticket has another title now
  expect(card.queryByText("Twice")).toBeNull(); // the description above is that text
});

test("an ordinary ticket asks for nothing", () => {
  expect(show({ fromOutside: false }, answer)).not.toHaveBeenCalled();
});
