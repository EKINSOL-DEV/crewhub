/* The dialog of a new external bot says what its key can read; the two kinds that only read have a sentence of their own. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

vi.mock("../../api/client", async (orig) => ({ ...((await orig()) as object), api: { get: async () => ({ projects: [] }) } }));
import { ExternalBotDialog } from "./ExternalBot";

afterEach(cleanup);

it("says that a bot that writes reads the tickets of every project", () => {
  render(<QueryClientProvider client={new QueryClient()}><ExternalBotDialog onClose={vi.fn()} /></QueryClientProvider>);
  const all = /can read the tickets of every project, also of a project it is not a member of/;
  expect(screen.getByText(all)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("checkbox", { name: "Read only", hidden: true }));
  expect(screen.queryByText(all)).toBeNull();
});
