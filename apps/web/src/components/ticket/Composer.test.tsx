import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { RichDoc } from "../richtext/RichTextEditor";
import { ToastProvider } from "../Toast";
import { Composer } from "./Composer";

type On = { onSuccess: (answer: { staysInReview: boolean; askerGoesOn: boolean }) => void; onError: (error: unknown) => void };
const post = vi.fn<(body: unknown, on: On) => void>();
vi.mock("../../state/session", () => ({ useSession: () => ({ principal: null }) }));
vi.mock("../../api/tickets", () => ({ usePostComment: () => ({ mutate: post, isPending: false }) }));
vi.mock("../richtext/RichTextEditor", async (real) => ({ ...(await real<object>()), default: ({ value }: { value: unknown }) => <p data-testid="field">{JSON.stringify(value)}</p> }));
afterEach(cleanup);

it("says that nothing was saved and keeps the text when the rules of the project cannot be read", () => {
  const words: RichDoc = { v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "paragraph", content: [{ type: "text", text: "My answer" }] }] } };
  function Page() {
    const [doc, setDoc] = useState<RichDoc | null>(words);
    return <ToastProvider><Composer ticketRef="AL-1" draft={{ doc, setDoc }} /></ToastProvider>;
  }
  post.mockImplementationOnce((_, on) => on.onError(new ApiError(503, "rules_unreadable", "x")));
  render(<Page />);
  fireEvent.click(screen.getByRole("button", { name: "Comment" }));
  expect(screen.getByRole("status")).toHaveTextContent("Nothing was saved: the rules of this project cannot be read now. Your text is still in the field.");
  expect(screen.getByTestId("field")).toHaveTextContent("My answer");
  const said = "The roles of this project cannot be read, so nothing was saved. Tell an admin of crewhub.";
  post.mockImplementationOnce((_, on) => on.onError(new ApiError(503, "roles_unreadable", said)));
  fireEvent.click(screen.getByRole("button", { name: "Comment" }));
  expect(screen.getByRole("status")).toHaveTextContent(said);
  expect(screen.getByTestId("field")).toHaveTextContent("My answer");
  post.mockImplementationOnce((_, on) => on.onSuccess({ staysInReview: true, askerGoesOn: true }));
  fireEvent.click(screen.getByRole("button", { name: "Comment" }));
  expect(screen.getByRole("status")).toHaveTextContent("Comment postedYour answer is saved. You cannot change the status of this ticket, so it stays in Review. Whoever asked you can go on with it now.");
  expect(screen.getByTestId("field")).not.toHaveTextContent("My answer");
});

it("says nothing of who asked when that one is gone", () => {
  post.mockImplementationOnce((_, on) => on.onSuccess({ staysInReview: true, askerGoesOn: false }));
  render(<ToastProvider><Composer ticketRef="AL-1" draft={{ doc: { v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "paragraph", content: [{ type: "text", text: "My answer" }] }] } }, setDoc: () => {} }} /></ToastProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Comment" }));
  expect(screen.getByRole("status")).toHaveTextContent(/^Comment postedYour answer is saved\. You cannot change the status of this ticket, so it stays in Review\.$/);
});

it("says only that the comment is posted, for nothing is delivered yet", () => {
  post.mockImplementationOnce((_, on) => on.onSuccess({ staysInReview: false, askerGoesOn: false }));
  const assigned = { ticket: { assignee: { kind: "agent", displayName: "Web lead" } } }; // a page may still hand over the whole ticket
  render(<ToastProvider><Composer {...assigned} ticketRef="AL-1" draft={{ doc: { v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "paragraph", content: [{ type: "text", text: "Hello" }] }] } }, setDoc: () => {} }} /></ToastProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Comment" }));
  expect(screen.getByRole("status")).toHaveTextContent(/^Comment posted$/);
});
