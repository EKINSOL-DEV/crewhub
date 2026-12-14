/* CL-253 piece 1: the grill card's answer box is the comment editor. A typed answer is sent as the editor's envelope (`body`), a chosen option as plain `text`, a rich answer is shown rich,
   and each question keeps its own draft. The editor itself is a stand-in here (TipTap has its own tests); what is asserted is what the card sends and shows. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

const answer = vi.fn();
const rich = { v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "bulletList", content: [{ type: "listItem", content: [{ type: "paragraph", content: [{ type: "text", text: "first step" }] }] }] }] } };
const question = (n: number, more: object = {}) => ({ position: n, questionCommentId: `cm_${n}`, question: `Question ${n}?`, answer: null, answerBody: null, answerCommentId: null, answeredAt: null, sent: false, round: 1, options: null, recommended: null, ...more });
const state: { questions: object[] } = { questions: [] };
vi.mock("../../state/session", () => ({ useSession: () => ({ principal: { kind: "user", id: "owner" } }) }));
vi.mock("../../api/tickets", () => ({
  useGrill: () => ({ isError: false, data: { grill: { questions: state.questions, total: state.questions.length, answered: state.questions.filter((q) => (q as { answer: unknown }).answer !== null).length, unsent: 0 } } }),
  useGrillWrites: () => ({ answer: { mutate: answer, isPending: false }, send: { mutate: vi.fn(), isPending: false, isError: false } }),
}));
vi.mock("../richtext/RichTextEditor", () => ({
  default: ({ value, onChange }: { value: unknown; onChange: (v: unknown) => void }) => (
    <textarea aria-label="editor" defaultValue={value ? "(rich draft)" : ""} onChange={(e) => onChange({ v: 1, profile: "ticket", doc: { type: "doc", content: e.target.value === "" ? [{ type: "paragraph" }] : [{ type: "paragraph", content: [{ type: "text", text: e.target.value }] }] } })} />
  ),
}));

import { GrillCard } from "./GrillCard";

afterEach(() => { cleanup(); vi.clearAllMocks(); });
const show = () => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false, enabled: false } } })}><GrillCard ticketRef="AP-1" kind="grill" /></QueryClientProvider>);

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
  expect(answer.mock.calls[1][0]).toEqual({ position: 2, text: "No" }); // a choice stays plain text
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
