/* CL-966: a comment of a report says that its file is gone, also in a reply, and asks only for a file that its own list does not name. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ToastProvider } from "../Toast";

const text = (id: string, name: string) => ({ v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "fileAttachment", attrs: { attachmentId: id, name } }] } });
const file = (id: string, filename: string, canRemove: boolean) => ({ id, filename, mime: "application/pdf", size: 2048, url: `/f/${id}`, canRemove, deletedComment: null, usedIn: [] });
const comment = (id: string, parentId: string | null, file: string, name: string, attachments: object[]) => ({
  id, reportId: "rp_1", parentId, rootId: "cm_1", author: { kind: "user", id: "ann", displayName: "Ann" }, body: text(file, `${name}.pdf`), bodyMarkdown: null, attachments,
  createdAt: "2026-12-23T10:00:00.000Z", editedAt: null, deletedAt: null, canDelete: false,
});
vi.mock("../../state/session", () => ({ useSession: () => ({ principal: null }) }));
vi.mock("../board/queries", () => ({ useProjectsAuthed: () => ({ data: undefined }) }));
vi.mock("../richtext/RichTextEditor", () => ({ default: () => null }));
vi.mock("../../api/reports", () => ({
  usePostReportComment: () => ({ isPending: false }),
  useReportComments: () => ({ isSuccess: true, data: [comment("cm_1", null, "at_000000000001", "plan", []), comment("cm_2", "cm_1", "at_000000000002", "note", []), comment("cm_3", null, "at_000000000003", "here", [{ id: "at_000000000003" }]), comment("cm_4", null, "at_000000000004", "mine", [file("at_000000000004", "mine.pdf", true), file("at_000000000005", "theirs.pdf", false)])] }),
}));

import { ReportComments } from "./ReportComments";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it("says of a removed file that it is not available", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => { asked.push(url); return Promise.resolve(new Response(null, { status: 404 })); });
  render(<QueryClientProvider client={new QueryClient()}><ToastProvider><ReportComments slug="alpha" number={1} /></ToastProvider></QueryClientProvider>);
  await waitFor(() => expect(screen.getAllByText(/^File not available: (plan|note)\.pdf$/)).toHaveLength(2));
  expect(screen.getByRole("link", { name: "here.pdf" })).toBeInTheDocument();
  expect(asked.filter((url) => url.includes("at_000000000003"))).toEqual([]);
});

it("has a button only at a file that this person may remove, and asks first", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => { asked.push(`${init?.method ?? "GET"} ${url}`); return Promise.resolve(new Response(null, { status: 204 })); });
  render(<QueryClientProvider client={new QueryClient()}><ToastProvider><ReportComments slug="alpha" number={1} /></ToastProvider></QueryClientProvider>);
  expect(screen.getAllByRole("button", { name: /^Remove / }).map((b) => b.getAttribute("aria-label"))).toEqual(["Remove mine.pdf"]);
  fireEvent.click(screen.getByRole("button", { name: "Remove mine.pdf" }));
  const box = screen.getByRole("dialog");
  expect(box).toHaveTextContent("Remove mine.pdf (2 KB)? Nobody can open it any more, and this cannot be undone. A backup made before this can still hold the file until that backup is removed.");
  const deleted = () => asked.filter((one) => one.startsWith("DELETE"));
  expect(deleted()).toEqual([]);
  fireEvent.click(within(box).getByRole("button", { name: "Remove file" }));
  await waitFor(() => expect(screen.getByText("mine.pdf was removed.")).toBeInTheDocument());
  expect(deleted()).toEqual(["DELETE /api/attachments/at_000000000004"]);
});
