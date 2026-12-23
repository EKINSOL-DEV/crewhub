import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { ApiError, api } from "../api/client";
import { Erase, Gone } from "./Erase";

afterEach(() => vi.restoreAllMocks());

const at = { projectId: "design", requestId: "r1", revision: 4, files: 2 };
const file = { id: "f1", filename: "week.csv", mime: "text/csv", size: 4, url: "/f1" };
const page = (props: Partial<Parameters<typeof Erase>[0]>) =>
  render(<QueryClientProvider client={new QueryClient()}><Erase at={at} files={[file]} ticket="AL-1" erased={false} {...props} /></QueryClientProvider>);

test("before anything goes the page says what stays with the ticket, and asks once more", () => {
  const post = vi.spyOn(api, "post").mockResolvedValue(undefined);
  page({});
  fireEvent.click(screen.getByText("Erase or remove…"));
  expect(screen.getByText(/Ticket AL-1 has its own copy .* nobody can take them out/)).toBeInTheDocument();
  fireEvent.click(screen.getByLabelText("Also remove its 2 files"));
  fireEvent.click(screen.getByText("Erase for good"));
  expect(screen.getByText("This cannot be undone. Erase it?")).toBeInTheDocument();
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Confirm"));
  return vi.waitFor(() => expect(post).toHaveBeenCalledWith("/api/intake/design/requests/r1/erase", { revision: 4, files: true }));
});

test("while Intake stands still the page says why, and otherwise that erasing waits", async () => {
  const said = "Nothing can be changed in Intake. Restart crewhub.";
  const post = vi.spyOn(api, "post").mockRejectedValueOnce(new ApiError(503, "unavailable", said, { reason: "standstill" }));
  page({});
  fireEvent.click(screen.getByText("Erase or remove…"));
  const erase = () => { fireEvent.click(screen.getByText("Erase for good")); fireEvent.click(screen.getByText("Confirm")); };
  erase();
  expect(await screen.findByRole("alert")).toHaveTextContent(said);
  post.mockRejectedValueOnce(new ApiError(503, "unavailable", "Erasing waits", null));
  erase();
  await vi.waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Erasing has to wait"));
});

test("whoever may not erase it finds no button", () => {
  page({ at: null });
  expect(screen.queryByRole("button")).toBeNull();
});

test("the page does not say erased while a copy still stands somewhere", () => {
  const erased = { by: "Ada", at: "2026-12-23T10:00:00Z" };
  const { rerender } = render(<Gone gone={{ erased, files: [], traces: true, failed: null }} />);
  expect(screen.queryByText(/was erased/)).toBeNull();
  expect(screen.getByText(/not finished yet/)).toBeInTheDocument();
  rerender(<Gone gone={{ erased, files: [], traces: true, failed: "files" }} />);
  expect(screen.getByText(/could not finish this.*disk with the uploaded files is connected/)).toBeTruthy();
  expect(screen.queryByText(/files of the database/)).toBeNull();
  rerender(<Gone gone={{ erased, files: [], traces: true, failed: "words" }} />);
  expect(screen.getByText(/could not finish this.*files of the database/)).toBeTruthy();
  expect(screen.queryByText(/uploaded files/)).toBeNull();
  rerender(<Gone gone={{ erased, files: [], traces: false, failed: null }} />);
  expect(screen.getByText("The text was erased by Ada")).toBeInTheDocument();
});
