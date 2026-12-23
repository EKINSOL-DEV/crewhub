/* The first ticket of the guided setup: when the answer is lost, nobody is told that nothing was made (a second try could make it twice). */
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError, api } from "../../api/client";
import { FirstTaskCard } from "./LeadRoad";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it.each([
  [new ApiError(0, "network", "x"), /^Something went wrong in crewhub\. Look whether your change was saved/],
  [new ApiError(403, "forbidden", "x"), /^The app could not make the ticket\. Nothing was changed/],
])("says what is known, and keeps the title", async (error, says) => {
  vi.spyOn(api, "post").mockRejectedValue(error);
  const road = { stage: "task", lead: { slug: "p", key: "P", name: "web-lead", project: "P" } } as never;
  render(<MemoryRouter><QueryClientProvider client={new QueryClient()}><FirstTaskCard road={road} onDone={() => undefined} /></QueryClientProvider></MemoryRouter>);
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "My first ticket" } });
  fireEvent.click(screen.getAllByRole("button")[0]);
  expect(await screen.findByRole("alert")).toHaveTextContent(says);
  expect(screen.getByRole("textbox")).toHaveValue("My first ticket");
});
