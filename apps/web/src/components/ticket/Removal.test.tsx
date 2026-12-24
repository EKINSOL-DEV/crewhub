/* CL-966: what the page says before a file or a comment goes, and what it then asks of the server. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { AttachmentOut, HistoryItem } from "../../api/types";
import { ToastProvider } from "../Toast";
import { AttachmentList } from "./AttachmentList";
import { HistoryLine } from "./History";
import { DeleteComment, type Home } from "./Removal";
import { FilesOf, RichView } from "./Rich";

vi.mock("../../state/session", () => ({ useSession: () => ({ principal: null }) }));
const file = (n: number, more: Partial<AttachmentOut> = {}): AttachmentOut => ({
  id: `at_00000000000${n}`, filename: `plan${n}.pdf`, mime: "application/pdf", size: 2048, width: null, height: null, url: `/f/${n}`, fromOutside: false,
  canRemove: true, deletedComment: null, usedIn: [], ...more,
});
const asked: string[] = [];
const answer = (status: number) => vi.stubGlobal("fetch", (url: string, init?: RequestInit) => { asked.push(`${init?.method ?? "GET"} ${url}`); return Promise.resolve(new Response(null, { status })); });
const show = (page: React.ReactNode) => render(<QueryClientProvider client={new QueryClient()}><ToastProvider>{page}</ToastProvider></QueryClientProvider>);
const list = (f: AttachmentOut, home: Home = "ticket") => show(<AttachmentList attachments={[f]} home={home} refresh={[]} />);
const comment = (files: AttachmentOut[], home: Home = "ticket") => {
  show(<DeleteComment files={files} author="Ann" path="/api/comments/cm_1" home={home} refresh={[]} />);
  fireEvent.click(screen.getByRole("button", { name: "Delete comment · Ann" }));
  const box = screen.getByRole("dialog");
  return { box, buttons: within(box).getAllByRole("button").map((b) => b.textContent) };
};
afterEach(() => { cleanup(); asked.length = 0; vi.unstubAllGlobals(); });

it("a file has the button only for who may remove it, and asks first", async () => {
  answer(204);
  list(file(1, { usedIn: [{ kind: "description", author: null }, { kind: "comment", author: "Ben" }] }));
  fireEvent.click(screen.getByRole("button", { name: "Remove plan1.pdf" }));
  const box = screen.getByRole("dialog");
  expect(box).toHaveTextContent("Remove plan1.pdf (2 KB)? Nobody can open it any more. It is also shown in the description and a comment by Ben. There it will say that the file is not available. This cannot be undone. The history keeps its name, its size, who removed it and when. A backup made before this can still hold the file until that backup is removed.");
  expect(asked).toEqual([]);
  fireEvent.click(within(box).getByRole("button", { name: "Remove file" }));
  await waitFor(() => expect(screen.getByText("plan1.pdf was removed.")).toBeInTheDocument());
  expect(asked).toEqual(["DELETE /api/attachments/at_000000000001"]);
  cleanup();
  list(file(1, { canRemove: false, deletedComment: { by: "Ann", at: "2026-12-23T10:00:00.000Z" } }));
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.getByText(/^From a comment that Ann deleted on .*23.*\.$/)).toBeInTheDocument();
});

it("deleting a comment asks whether its files go too", async () => {
  answer(204);
  const { box, buttons } = comment([file(1), file(2), file(3, { usedIn: [{ kind: "comment", author: "Ben" }] })]);
  expect(box).toHaveTextContent("It has 2 files: plan1.pdf (2 KB), plan2.pdf (2 KB). Should they go too?");
  expect(box).toHaveTextContent("plan3.pdf stays: it is also used in a comment by Ben.");
  expect(buttons).toEqual(["Delete comment and files", "Delete comment, keep files", "Cancel"]);
  expect(within(box).getAllByRole("button")).not.toContain(document.activeElement); // no answer is chosen beforehand
  fireEvent.click(within(box).getByRole("button", { name: "Delete comment and files" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(asked).toEqual(["DELETE /api/comments/cm_1?files=remove"]);
});

it("offers only what the server would do", () => {
  const bare = comment([]);
  expect(bare.buttons).toEqual(["Delete comment", "Cancel"]);
  expect(bare.box).toHaveTextContent("the first 500 characters of its text. The whole text stays in the database, but nobody can read more of it in crewhub.");
  cleanup();
  const kept = comment([file(1), file(2, { canRemove: false })]);
  expect(kept.buttons).toEqual(["Delete comment", "Cancel"]);
  expect(kept.box).toHaveTextContent("They stay: everybody who can read this ticket can still open them");
  fireEvent.click(within(kept.box).getByRole("button", { name: "Delete comment" }));
  expect(asked).toEqual([]);
  cleanup();
  const report = comment([file(1)], "report");
  expect(report.buttons).toEqual(["Delete comment", "Cancel"]);
  expect(report.box).toHaveTextContent(/crewhub keeps who deleted it and when\. Nobody can read its text in crewhub any more, but it stays in the database\. ?Its file goes too: plan1\.pdf \(2 KB\)\./);
  cleanup();
  const both = comment([file(1, { usedIn: [{ kind: "description", author: null }] }), file(2, { canRemove: false })], "report");
  expect(both.box).toHaveTextContent("Its 2 files go too: plan1.pdf (2 KB), plan2.pdf (2 KB).");
  expect(both.box).toHaveTextContent("plan1.pdf is also shown in the report. There it will say that the file is not available.");
});

it("a text says of a removed file that it is not available, and only when the server says so", async () => {
  const body = { v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "fileAttachment", attrs: { attachmentId: file(1).id, name: "plan1.pdf" } }] } } as never;
  answer(503);
  show(<FilesOf attachments={[file(2)]}><RichView body={body} /></FilesOf>);
  await waitFor(() => expect(asked).toHaveLength(1));
  expect(screen.getByRole("link", { name: "plan1.pdf" })).toBeInTheDocument();
  cleanup();
  answer(404);
  show(<FilesOf attachments={[file(2)]}><RichView body={body} /></FilesOf>);
  expect(await screen.findByText("File not available: plan1.pdf")).toBeInTheDocument();
});

it("the history names the file that was removed", () => {
  const item = { field: "attachment.removed", old: { filename: "plan1.pdf", size: 2048 }, new: null, ts: "2026-12-23T10:00:00.000Z", actor: { kind: "user", id: "ann", displayName: "Ann" } } as unknown as HistoryItem;
  show(<ul><HistoryLine item={item} /></ul>);
  expect(screen.getByText(/removed the file plan1.pdf \(2 KB\)/)).toBeInTheDocument();
});
