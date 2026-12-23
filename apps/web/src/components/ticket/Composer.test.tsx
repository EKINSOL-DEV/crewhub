import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { Ticket } from "../../api/types";
import type { RichDoc } from "../richtext/RichTextEditor";
import { ToastProvider } from "../Toast";
import { Composer } from "./Composer";

type On = { onSuccess: (answer: { staysInReview: boolean }) => void; onError: (error: unknown) => void };
const post = vi.fn<(body: unknown, on: On) => void>();
vi.mock("../../state/session", () => ({ useSession: () => ({ principal: null }) }));
vi.mock("../../api/tickets", () => ({ usePostComment: () => ({ mutate: post, isPending: false }) }));
vi.mock("../richtext/RichTextEditor", async (real) => ({ ...(await real<object>()), default: ({ value }: { value: unknown }) => <p data-testid="field">{JSON.stringify(value)}</p> }));
afterEach(cleanup);

it("says that nothing was saved and keeps the text when the rules of the project cannot be read", () => {
  const words: RichDoc = { v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "paragraph", content: [{ type: "text", text: "My answer" }] }] } };
  function Page() {
    const [doc, setDoc] = useState<RichDoc | null>(words);
    return <ToastProvider><Composer ticketRef="AL-1" ticket={{ assignee: null } as Ticket} draft={{ doc, setDoc }} /></ToastProvider>;
  }
  post.mockImplementationOnce((_, on) => on.onError(new ApiError(503, "rules_unreadable", "x")));
  render(<Page />);
  fireEvent.click(screen.getByRole("button", { name: "Comment" }));
  expect(screen.getByRole("status")).toHaveTextContent("Nothing was saved: the rules of this project cannot be read now. Your text is still in the field.");
  expect(screen.getByTestId("field")).toHaveTextContent("My answer");
  post.mockImplementationOnce((_, on) => on.onSuccess({ staysInReview: true }));
  fireEvent.click(screen.getByRole("button", { name: "Comment" }));
  expect(screen.getByRole("status")).toHaveTextContent("Comment postedThe ticket no longer waits for you, but it stays in Review: a rule of this project keeps you from moving it.");
  expect(screen.getByTestId("field")).not.toHaveTextContent("My answer");
});
