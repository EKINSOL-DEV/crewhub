import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { ApiError, api } from "../api/client";
import { Erase, Gone } from "./Erase";

afterEach(() => vi.restoreAllMocks());

const at = { projectId: "design", requestId: "r1", revision: 4, files: 2, became: ["AL-7"], cameFrom: "AL-3" };
const file = { id: "f1", filename: "week.csv", mime: "text/csv", size: 4, url: "/f1" };
const page = (props: Partial<Parameters<typeof Erase>[0]>) =>
  render(<QueryClientProvider client={new QueryClient()}><Erase at={at} files={[file]} ticket="AL-1" erased={false} {...props} /></QueryClientProvider>);

test("before anything goes the page says what stays with the ticket, and asks once more", () => {
  const post = vi.spyOn(api, "post").mockResolvedValue(undefined);
  page({});
  fireEvent.click(screen.getByText("Erase or remove…"));
  expect(screen.getByText(/Ticket AL-1 has its own copy .* nobody can take them out/)).toBeInTheDocument();
  expect(screen.getByText(/A comment that was deleted there is only hidden: its text stays too\. Questions that were asked there stay as well, with their choices and answers\.$/)).toBeInTheDocument();
  expect(screen.getByText("The text of a reply that became a new request also stands there: AL-7. Erase it there too.")).toBeInTheDocument();
  expect(screen.getByText("This text came from a reply to AL-3 and also stands there. Erase it there too.")).toBeInTheDocument();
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
  const { rerender } = render(<Gone gone={{ erased, files: [], traces: true, failed: null, stays: { text: false, files: 0, name: false } }} />);
  expect(screen.queryByText(/was erased/)).toBeNull();
  expect(screen.getByText(/not finished yet/)).toBeInTheDocument();
  rerender(<Gone gone={{ erased, files: [], traces: true, failed: "files", stays: { text: false, files: 0, name: false } }} />);
  expect(screen.getByText(/could not finish this.*disk with the uploaded files is connected/)).toBeTruthy();
  expect(screen.queryByText(/files of the database/)).toBeNull();
  rerender(<Gone gone={{ erased, files: [], traces: true, failed: "words", stays: { text: false, files: 0, name: false } }} />);
  expect(screen.getByText(/could not finish this.*files of the database/)).toBeTruthy();
  expect(screen.queryByText(/uploaded files/)).toBeNull();
  rerender(<Gone gone={{ erased, files: [], traces: false, failed: null, stays: { text: false, files: 0, name: false } }} />);
  expect(screen.getByText("The text was erased by Ada")).toBeInTheDocument();
});

test("what an erase could not take away is said by its kind, and who can take it away only when it is of this request", () => {
  const erased = { by: "Ada", at: "2026-12-23T10:00:00Z" };
  const page = (stays: { text: boolean; files: number; name: boolean }) => <Gone gone={{ erased, files: [], traces: false, failed: null, stays }} />;
  const view = render(page({ text: true, files: 0, name: false }));
  expect(screen.getByText(/^A piece of text of this request stayed/)).toBeInTheDocument();
  expect(screen.getByText(/^Nobody can take it away on this page/)).toBeInTheDocument();
  expect(screen.queryByText(/file/)).toBeNull();
  view.rerender(page({ text: false, files: 1, name: false }));
  expect(screen.getByText(/^One file of this request stayed/)).toBeInTheDocument();
  view.rerender(page({ text: false, files: 2, name: false }));
  expect(screen.getByText(/^2 files of this request stayed/)).toBeInTheDocument();
  view.rerender(page({ text: false, files: 0, name: true }));
  expect(screen.getByText(/^A file stayed in this project, with its name.* Only whoever runs this server can take it away\.$/)).toBeInTheDocument();
  expect(screen.queryByText(/Nobody can take it away/)).toBeNull();
});
