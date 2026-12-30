/* CL-966: what the page says before a file or a comment goes, and what it then asks of the server. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { AttachmentOut, HistoryItem } from "../../api/types";
import { ToastProvider } from "../Toast";
import { AttachmentList } from "./AttachmentList";
import { HistoryLine } from "./History";
import { EraseText, ErasedLine, type EraseKind } from "./Erase";
import { DeleteComment, type Home } from "./Removal";
import { FilesOf, RichView } from "./Rich";

const who: { principal: { role: string } | null } = { principal: null };
vi.mock("../../state/session", () => ({ useSession: () => who }));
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
afterEach(() => { cleanup(); asked.length = 0; who.principal = null; vi.unstubAllGlobals(); });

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
  expect(report.box).toHaveTextContent(/crewhub keeps who deleted it and when\. Nobody can read its text in crewhub any more, but it stays in the database\. An admin can erase the text for good after that\. ?Its file goes too: plan1\.pdf \(2 KB\)\./);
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

/* CL-967: erasing the kept text for good. */
const COPIES = "Replies, other tickets, reports and chats that repeat the text keep it, and so does an agent that read it.";
const FILES = "Its files stay too: remove those with their own button.";
const erase = (kind: EraseKind, label: string) => {
  show(<EraseText kind={kind} path="/api/comments/cm_1" editedAt="2026-12-23T10:00:00.000Z" refresh={[]} />);
  fireEvent.click(screen.getByRole("button", { name: label }));
  return screen.getByRole("dialog");
};

it("asks before it erases, says what stays, and sends what this page read", async () => {
  const sent: unknown[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => { sent.push([init?.method, url, JSON.parse(String(init?.body))]); return Promise.resolve(new Response(null, { status: 204 })); });
  const box = erase("text", "Erase its text…");
  expect(box).toHaveTextContent("Erase the text of this comment for good? It goes from the comment and from the history of this ticket, also what stood there before and after each edit. This cannot be undone.");
  expect(box).toHaveTextContent(`a line that says who erased it and when. ${FILES} ${COPIES}`);
  expect(box).toHaveTextContent("If such a backup is put back, the text is back too: erase it again.");
  expect(sent).toEqual([]);
  fireEvent.click(within(box).getByRole("button", { name: "Erase for good" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(sent).toEqual([["POST", "/api/comments/cm_1/erase", { editedAt: "2026-12-23T10:00:00.000Z", what: "text" }]]);
  cleanup();
  for (const [kind, label] of [["older", "Erase its older texts…"], ["card", "Erase this question and its answer…"]] as const) {
    expect(erase(kind, label)).not.toHaveTextContent(FILES);
    cleanup();
  }
});

it("says the refusal of the server, and claims nothing when no clear answer came", async () => {
  const refusal = "Nothing was erased: somebody changed this comment in between. Look at it again first.";
  const press = () => fireEvent.click(within(erase("text", "Erase its text…")).getByRole("button", { name: "Erase for good" }));
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ error: { code: "conflict", message: refusal } }), { status: 409 })));
  press();
  expect(await screen.findByText(refusal)).toBeInTheDocument();
  cleanup();
  vi.stubGlobal("fetch", () => Promise.reject(new TypeError("lost")));
  press();
  expect(await screen.findByText("No clear answer came back. Reload the page: it says whether this was erased.")).toBeInTheDocument();
});

it("the question at deleting says who can erase the text after it", () => {
  expect(comment([]).box).toHaveTextContent("An admin can erase the text for good after that.");
  cleanup();
  who.principal = { role: "admin" };
  expect(comment([]).box).toHaveTextContent("You can erase the text for good after that.");
});

it("in the place of the text stands who erased it, and the history says what", () => {
  const erased = { by: "Ann", at: "2026-12-23T10:00:00.000Z", answers: false };
  show(<><ErasedLine erased={erased} /><ErasedLine erased={{ ...erased, answers: true }} /><ErasedLine erased={erased} card /></>);
  expect(screen.getByText(/^The text of this comment was erased by Ann, [^.]*23[^.]*\.$/)).toBeInTheDocument();
  expect(screen.getByText(/^The text of this comment was erased by Ann, .*\. The other answers are on the card\.$/)).toBeInTheDocument();
  expect(screen.getByText(/^This question and its answer were erased by Ann, /)).toBeInTheDocument();
  cleanup();
  const item = (what: string) => ({ field: "comment.erased", old: null, new: { commentId: "cm_1", what }, ts: "2026-12-23T10:00:00.000Z", actor: { kind: "user", id: "ann", displayName: "Ann" } }) as unknown as HistoryItem;
  show(<ul><HistoryLine item={item("text")} /><HistoryLine item={item("older")} /><HistoryLine item={item("question")} /></ul>);
  for (const words of [/erased the text of a comment/, /erased the older texts of a comment/, /erased a question and its answer/]) expect(screen.getByText(words)).toBeInTheDocument();
});
