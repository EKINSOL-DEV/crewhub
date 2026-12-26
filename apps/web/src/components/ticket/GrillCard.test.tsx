/* CL-253 piece 1: the grill card's answer box is the comment editor. A typed answer is sent as the editor's envelope (`body`), a chosen option as plain `text`, a rich answer is shown rich,
   and each question keeps its own draft. The editor itself is a stand-in here (TipTap has its own tests); what is asserted is what the card sends and shows. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

const answer = vi.fn();
const refetch = vi.fn();
const rich = { v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "bulletList", content: [{ type: "listItem", content: [{ type: "paragraph", content: [{ type: "text", text: "first step" }] }] }] }] } };
const question = (n: number, more: object = {}) => ({ position: n, questionCommentId: `cm_${n}`, question: `Question ${n}?`, answer: null, answerBody: null, answerCommentId: null, answeredAt: null, sent: false, round: 1, options: null, recommended: null, ...more });
const state: { questions: object[] } = { questions: [] };
vi.mock("../../state/session", () => ({ useSession: () => ({ principal: { kind: "user", id: "owner" } }) }));
vi.mock("../../api/tickets", () => ({
  useGrill: () => ({ isError: false, refetch, data: { grill: { questions: state.questions, total: state.questions.length, answered: state.questions.filter((q) => (q as { answer: unknown }).answer !== null).length, unsent: 0 } } }),
  useGrillWrites: () => ({ answer: { mutate: answer, isPending: false }, send: { mutate: vi.fn(), isPending: false, isError: false } }),
}));
vi.mock("../richtext/RichTextEditor", () => ({
  default: ({ value, onChange }: { value: unknown; onChange: (v: unknown) => void }) => (
    <textarea aria-label="editor" defaultValue={value ? "(rich draft)" : ""} onChange={(e) => onChange({ v: 1, profile: "ticket", doc: { type: "doc", content: e.target.value === "" ? [{ type: "paragraph" }] : [{ type: "paragraph", content: [{ type: "text", text: e.target.value }] }] } })} />
  ),
}));

import { ApiError } from "../../api/client";
import type { ApiErrorCode } from "../../api/types.generated";
import { GrillCard } from "./GrillCard";

afterEach(() => { cleanup(); vi.clearAllMocks(); });
const client = new QueryClient({ defaultOptions: { queries: { retry: false, enabled: false } } });
const card = () => <QueryClientProvider client={client}><GrillCard ticketRef="AP-1" kind="grill" /></QueryClientProvider>;
const show = () => render(card());

it("sends a typed answer as the editor's body, a chosen option as plain text, and keeps a draft per question", async () => {
  state.questions = [question(1), question(2, { options: ["Yes", "No"], recommended: "Yes" })];
  show();
  const first = screen.getByTestId("grill-q-1");
  await userEvent.type(first.querySelector("textarea")!, "Do it in three steps");
  const second = screen.getByTestId("grill-q-2");
  expect(second.querySelector("textarea")).toBeNull(); // a choice question's box is folded behind one Button until it is wanted
  await userEvent.click(within(second).getByRole("button", { name: "Or write your own answer" }));
  expect(second.querySelector("textarea")).toHaveValue(""); // another question's box is not the same draft
  await userEvent.click(first.querySelector("button[aria-disabled]:not([aria-pressed])") ?? screen.getAllByRole("button", { name: "Save answer" })[0]);
  expect(answer.mock.calls[0][0]).toMatchObject({ position: 1, body: { v: 1, profile: "ticket", doc: { content: [{ type: "paragraph", content: [{ type: "text", text: "Do it in three steps" }] }] } } });
  expect(answer.mock.calls[0][0]).not.toHaveProperty("text");
  await userEvent.click(screen.getByRole("button", { name: /^No$/ }));
  expect(answer.mock.calls[1][0]).toEqual({ position: 2, text: "No", startedFrom: null }); // a choice stays plain text
});

it("shows a rich answer as rich and offers to change it", () => {
  state.questions = [question(1, { answer: "first step", answerBody: rich })];
  show();
  expect(screen.getByTestId("grill-q-1").querySelector("ul li")).toHaveTextContent("first step"); // the list is rendered, not flattened
  expect(screen.getByRole("button", { name: "Change" })).toBeInTheDocument();
});

it("a several-choice question toggles its options and saves the chosen labels as a LIST (plus the person's words as the body)", async () => {
  state.questions = [question(1, { options: ["red", "green", "blue"], multiple: true })];
  show();
  const box = screen.getByTestId("grill-q-1");
  const save = screen.getByRole("button", { name: "Save answer" });
  expect(save).toHaveAttribute("aria-disabled", "true"); // nothing chosen, nothing written
  await userEvent.click(screen.getByRole("button", { name: "red" }));
  await userEvent.click(screen.getByRole("button", { name: "blue" }));
  await userEvent.click(screen.getByRole("button", { name: "green" }));
  await userEvent.click(screen.getByRole("button", { name: "green" })); // toggled off again
  expect(screen.getByRole("button", { name: "red" })).toHaveAttribute("aria-pressed", "true");
  expect(answer).not.toHaveBeenCalled(); // a toggle saves nothing
  expect(box.querySelector("textarea")).toBeNull(); // folded; Save stays
  await userEvent.click(within(box).getByRole("button", { name: "Add your own words (optional)" }));
  await userEvent.type(box.querySelector("textarea")!, "but only the dark ones");
  await userEvent.click(screen.getByRole("button", { name: "Save answer" }));
  expect(answer.mock.calls[0][0]).toMatchObject({ position: 1, chosen: ["red", "blue"], body: { doc: { content: [{ type: "paragraph", content: [{ type: "text", text: "but only the dark ones" }] }] } } }); // the LIST goes to the server, the words as the body
});

it("an answered several-choice question shows its labels as picked again", () => {
  state.questions = [question(1, { options: ["red", "green", "blue"], multiple: true, chosen: ["red", "blue"], answer: "red; blue", answerBody: { v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "paragraph", content: [{ type: "text", text: "red; blue" }] }] } } })];
  show();
  expect(screen.getByRole("button", { name: "red" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("button", { name: "green" })).toHaveAttribute("aria-pressed", "false");
});

it("restores a several-choice answer from the server's list, and a words-only answer keeps ALL of its text", () => {
  const body = (...paragraphs: string[]) => ({ v: 1, profile: "ticket", doc: { type: "doc", content: paragraphs.map((text) => ({ type: "paragraph", content: [{ type: "text", text }] })) } });
  state.questions = [
    question(1, { options: ["red", "green; dark"], multiple: true, chosen: ["green; dark"], answer: "green; dark", answerBody: body("green; dark") }), // a label with "; " is picked as one label
    question(2, { options: ["red", "blue"], multiple: true, chosen: null, answer: "none of those\nreally", answerBody: body("none of those", "really") }), // words only: nothing chosen
  ];
  show();
  const first = within(screen.getByTestId("grill-q-1"));
  expect(first.getByRole("button", { name: "green; dark" })).toHaveAttribute("aria-pressed", "true");
  expect(first.getByRole("button", { name: "red" })).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByTestId("grill-q-1").querySelector("textarea")).toBeNull(); // nothing after the labels paragraph: the box stays folded
  expect(screen.getByTestId("grill-q-2").querySelector("textarea")).toHaveValue("(rich draft)"); // the first paragraph is not dropped
});

type Sent = { startedFrom: object | null; body?: unknown; text?: string };
const saved = (id: string, text: string, more: object = {}) => ({ answer: text, answerCommentId: id, answerEditedAt: null, answerBody: { v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "paragraph", content: [{ type: "text", text }] }] } }, ...more });
/** The save that ran last is refused, and what is read after it is `now`. */
async function refused(view: ReturnType<typeof show>, code: ApiErrorCode, now: object | null) {
  refetch.mockImplementationOnce(() => {
    if (!now) return Promise.resolve({ isError: true, data: { grill: { questions: state.questions } } });
    state.questions = [now];
    return Promise.resolve({ isError: false, data: { grill: { questions: state.questions } } });
  });
  await act(async () => { answer.mock.lastCall![1].onError(new ApiError(409, code, "no")); await Promise.resolve(); });
  view.rerender(card()); // the real query draws the card again after a read
}
const box = () => screen.getByTestId("grill-q-1").querySelector("textarea");
const save = () => userEvent.click(screen.getByRole("button", { name: "Save answer" }));
const began = () => (answer.mock.lastCall![0] as Sent).startedFrom;

it("an answer that was changed elsewhere is shown beside what the person filled in, and every later change refuses again", async () => {
  state.questions = [question(1)];
  const view = show();
  await userEvent.type(box()!, "mine");
  state.questions = [question(1, saved("cm_a", "theirs"))]; // read again by itself, while the person types
  view.rerender(card());
  expect(box()).toHaveValue("mine");
  await save();
  expect(began()).toBeNull(); // it says what the person began from, not what was read since
  await refused(view, "answer_changed", question(1, saved("cm_a", "theirs")));
  const alert = screen.getByRole("alert");
  expect(alert).toHaveTextContent("This answer was changed somewhere else, so yours was not saved. The answer that is saved now stands above.");
  expect(screen.getByText("Saved now").compareDocumentPosition(box()!)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  expect(screen.getByText("theirs")).toBeInTheDocument();
  expect(box()).toHaveValue("mine");
  state.questions = [question(1, saved("cm_a", "third", { answerEditedAt: "2026-01-02T00:00:00.000Z" }))];
  view.rerender(card());
  await save();
  expect(began()).toEqual({ answerCommentId: "cm_a", editedAt: null }); // the second one: a third is refused again
  await refused(view, "answer_changed", null); // and when it cannot be read again, nothing moves on
  expect(screen.getByRole("alert")).toHaveTextContent("The answer could not be saved. Nothing was changed. Try again.");
  await save();
  expect(began()).toEqual({ answerCommentId: "cm_a", editedAt: null });
  await refused(view, "answer_changed", state.questions[0]);
  await save();
  expect(began()).toEqual({ answerCommentId: "cm_a", editedAt: "2026-01-02T00:00:00.000Z" });
  expect((answer.mock.lastCall![0] as Sent).body).toMatchObject({ doc: { content: [{ content: [{ text: "mine" }] }] } });
});

it("an answer that was removed or sent elsewhere: the words of the person stay, and nothing empty is called saved", async () => {
  state.questions = [question(1, saved("cm_a", "first"))];
  const view = show();
  await userEvent.click(screen.getByRole("button", { name: "Change" }));
  await userEvent.type(box()!, " and mine");
  await save();
  expect(began()).toEqual({ answerCommentId: "cm_a", editedAt: null });
  await refused(view, "answer_changed", question(1));
  expect(screen.getByRole("alert")).toHaveTextContent("The answer that stood here was removed somewhere else, so yours was not saved.");
  expect(screen.queryByText("Saved now")).toBeNull();
  const field = box();
  await save();
  expect(began()).toBeNull();
  await refused(view, "conflict", question(1, saved("cm_b", "theirs", { sent: true })));
  expect(screen.getByRole("alert")).toHaveTextContent("The answers were sent already, so yours was not saved.");
  expect(screen.getByText("theirs")).toBeInTheDocument();
  state.questions = [...state.questions, question(2, { round: 2 })]; // a new round: the old one is not folded away over the words
  view.rerender(card());
  expect(box()).toBe(field);
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.getByRole("button", { name: /earlier/i })).toBeInTheDocument();
});

it("a choice says which answer it began from, and a refused one is chosen again", async () => {
  const two = { options: ["Yes", "No"] };
  state.questions = [question(1, two)];
  const view = show();
  await userEvent.click(screen.getByRole("button", { name: "Yes" }));
  await refused(view, "answer_changed", question(1, { ...two, ...saved("cm_a", "No") }));
  expect(screen.getByRole("alert")).toHaveTextContent("so your choice was not saved. Look at the answer that is saved now");
  expect(screen.getByText("Saved now")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Yes" }));
  expect(began()).toEqual({ answerCommentId: "cm_a", editedAt: null });
  await refused(view, "answer_changed", question(1, two));
  expect(screen.getByRole("alert")).toHaveTextContent("The answer that stood here was removed somewhere else, so your choice was not saved. Choose again if you want it.");
  state.questions = [question(1, { ...two, ...saved("cm_c", "No") })]; // nothing filled in: it follows what is on the screen
  view.rerender(card());
  await userEvent.click(screen.getByRole("button", { name: "Already handled" }));
  expect(began()).toEqual({ answerCommentId: "cm_c", editedAt: null });
  const now = question(1, { ...two, ...saved("cm_c", "Already handled (done outside this card)", { answerEditedAt: "2026-01-03T00:00:00.000Z" }) });
  state.questions = [now];
  act(() => { answer.mock.lastCall![1].onSuccess({ grill: { questions: state.questions } }); });
  view.rerender(card());
  expect(screen.queryByRole("alert")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Yes" }));
  expect(began()).toEqual({ answerCommentId: "cm_c", editedAt: "2026-01-03T00:00:00.000Z" });
});

/* The question goes away while somebody types: what was typed stays, to copy; nothing of an erased question stays. */
const withdrawn = { withdrawnAt: "2026-12-26T10:00:00.000Z", withdrawnBy: "web-lead", withdrawnByName: "web-lead" };
const erased = { ...withdrawn, erased: { by: "Sam", at: "2026-12-26T10:05:00.000Z" } };
const WITHDRAWN = "This question was withdrawn, so what you typed cannot be sent. It is still here: copy it before you leave this page.";
const ERASED = "This question was erased, so what you typed cannot be sent. It is still here: copy it before you leave this page.";
const GONE_TOO = "This question and its answer were erased. What you filled in began from those words, so it is gone too.";
const becomes = (view: ReturnType<typeof show>, ...now: object[]) => { state.questions = now; view.rerender(card()); };

it("keeps what was typed when the question is withdrawn, and then erased: read-only, said aloud, with the focus on it", async () => {
  state.questions = [question(1), question(2, { round: 2 })];
  const view = show();
  await userEvent.type(screen.getByTestId("grill-q-1").querySelector("textarea")!, "My long answer");
  becomes(view, question(1, withdrawn), question(2, { round: 2 }));
  let kept = screen.getByRole("textbox", { name: "What you typed" });
  expect(kept).toHaveValue("My long answer");
  expect(kept).toHaveAttribute("readonly");
  expect(kept).toHaveFocus(); // the box that had it is gone
  expect(screen.getByRole("alert")).toHaveTextContent(WITHDRAWN);
  expect(within(screen.getByTestId("grill-q-1")).queryByRole("button", { name: "Save answer" })).toBeNull();
  becomes(view, question(1, { ...erased, question: "SECRET?", options: ["SECRET"], recommended: "SECRET", chosen: ["SECRET"] }), question(2, { round: 2 }));
  kept = screen.getByRole("textbox", { name: "What you typed" });
  expect(kept).toHaveValue("My long answer");
  expect(kept).toHaveFocus();
  expect(screen.getByRole("alert")).toHaveTextContent(ERASED);
  expect(view.container.innerHTML).not.toContain("SECRET");
});

it("does not take the focus from another place, and shows no box when nothing was typed", async () => {
  state.questions = [question(1), question(2), question(3)];
  const view = show();
  await userEvent.type(screen.getByTestId("grill-q-1").querySelector("textarea")!, "Mine");
  const other = screen.getByTestId("grill-q-2").querySelector("textarea")!;
  await userEvent.click(other);
  becomes(view, question(1, withdrawn), question(2), question(3, withdrawn));
  expect(other).toHaveFocus();
  expect(screen.getAllByRole("textbox", { name: "What you typed" })).toHaveLength(1);
  expect(within(screen.getByTestId("grill-q-3")).queryByRole("alert")).toBeNull();
});

it("a text that began from the erased words goes with them, and the card says so; one typed anew after that stays", async () => {
  const suggested = [question(1, { recommended: "SECRET plan" }), question(2, { recommended: "SECRET plan" })];
  state.questions = suggested;
  const view = show();
  for (const n of [1, 2]) await userEvent.click(within(screen.getByTestId(`grill-q-${n}`)).getByRole("button", { name: /SECRET plan/ }));
  await userEvent.type(screen.getByTestId("grill-q-1").querySelector("textarea")!, " and more");
  const second = screen.getByTestId("grill-q-2").querySelector("textarea")!;
  await userEvent.clear(second);
  await userEvent.type(second, "All mine");
  becomes(view, question(1, withdrawn), question(2, withdrawn));
  expect(screen.getAllByRole("textbox", { name: "What you typed" })).toHaveLength(2); // the question still stands there
  becomes(view, question(1, erased), question(2, erased));
  expect(within(screen.getByTestId("grill-q-1")).getByRole("alert")).toHaveTextContent(GONE_TOO);
  expect(within(screen.getByTestId("grill-q-1")).queryByRole("textbox")).toBeNull();
  expect(within(screen.getByTestId("grill-q-2")).getByRole("textbox", { name: "What you typed" })).toHaveValue("All mine");
  expect(view.container.innerHTML).not.toContain("SECRET");
});

it("a changed answer that was sent and then erased goes too: it began from the saved words", async () => {
  const saved = question(1, { answer: "SECRET", answerBody: rich, answerCommentId: "cm_a" });
  state.questions = [saved];
  const view = show();
  await userEvent.click(screen.getByRole("button", { name: "Change" }));
  await userEvent.type(screen.getByTestId("grill-q-1").querySelector("textarea")!, " more");
  becomes(view, { ...saved, sent: true });
  becomes(view, question(1, { sent: true, answerCommentId: "cm_a", erased: erased.erased }));
  expect(screen.getByRole("alert")).toHaveTextContent(GONE_TOO);
  expect(screen.queryByRole("textbox")).toBeNull();
});

it("words typed on while their first part was being saved go with the erased answer", async () => {
  state.questions = [question(1)];
  const view = show();
  const box = screen.getByTestId("grill-q-1").querySelector("textarea")!;
  await userEvent.type(box, "SECRET");
  await userEvent.click(screen.getByRole("button", { name: "Save answer" }));
  await userEvent.type(box, " and more");
  const saved = question(1, { answer: "SECRET", answerCommentId: "cm_a" });
  act(() => answer.mock.calls[0][1].onSuccess({ grill: { questions: [saved] } }));
  becomes(view, { ...saved, sent: true });
  becomes(view, question(1, { sent: true, answerCommentId: "cm_a", erased: erased.erased }));
  expect(screen.getByRole("alert")).toHaveTextContent(GONE_TOO);
  expect(view.container.innerHTML).not.toContain("SECRET");
});

it("a refused save on a question that was withdrawn meanwhile says that, not to try again", async () => {
  state.questions = [question(1)];
  const view = show();
  await userEvent.type(screen.getByTestId("grill-q-1").querySelector("textarea")!, "Too late");
  refetch.mockImplementation(async () => { state.questions = [question(1, withdrawn)]; return { isError: false, data: { grill: { questions: state.questions } } }; });
  await userEvent.click(screen.getByRole("button", { name: "Save answer" }));
  await act(async () => answer.mock.calls[0][1].onError(new ApiError(409, "conflict" as ApiErrorCode, "This question was withdrawn")));
  view.rerender(card());
  expect(screen.getAllByRole("alert").map((a) => a.textContent)).toEqual([WITHDRAWN]);
  expect(screen.getByRole("textbox", { name: "What you typed" })).toHaveValue("Too late");
});
