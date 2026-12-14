/* CL-687 step 7: a release's notes and a conflict. Someone else saved the notes while a person was typing: the save answers 409, and "Reload" must keep what the person typed (the editor stays open and
   the next save carries the current revision). The editor is a stand-in (TipTap has its own tests); what is asserted is what the person sees and what the next save sends. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "../api/client";

const patch = vi.fn();
const refetch = vi.fn();
vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin: true, status: "authed", principal: null }) }));
vi.mock("../components/Toast", () => ({ useToast: () => ({ toast: vi.fn(), toastError: vi.fn() }) }));
vi.mock("../api/releases", async (orig) => ({ ...((await orig()) as object), usePatchRelease: () => ({ mutate: patch, isPending: false }), useRelease: () => ({ refetch }) }));
vi.mock("../components/richtext/RichTextEditor", async (orig) => ({
  ...((await orig()) as object),
  default: ({ value, onChange }: { value: { doc: { content: { content?: { text: string }[] }[] } } | null; onChange: (v: unknown) => void }) => (
    <textarea aria-label="editor" value={value?.doc.content[0]?.content?.[0]?.text ?? ""} onChange={(e) => onChange({ v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "paragraph", content: [{ type: "text", text: e.target.value }] }] } })} />
  ),
}));

import { Notes } from "./Release";

afterEach(() => { cleanup(); vi.clearAllMocks(); });
const saved = { v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "paragraph", content: [{ type: "text", text: "saved notes" }] }] } };
const release = { id: "rl_1", deletedAt: null, revision: 7, body: saved, bodyMarkdown: "saved notes", checklist: [] } as never;

it("Reload after a conflict keeps the typed text, stays in the editor, and the next save carries the current revision", async () => {
  refetch.mockResolvedValue({ data: { release: { revision: 8 } } });
  const user = userEvent.setup();
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><Notes release={release} slug="p" /></MemoryRouter></QueryClientProvider>);
  await user.click(screen.getByRole("button", { name: /edit notes/i }));
  await user.clear(screen.getByLabelText("editor"));
  await user.type(screen.getByLabelText("editor"), "my new notes");
  await user.click(screen.getByRole("button", { name: /^save notes$/i }));
  expect(patch.mock.calls[0][0].revision).toBe(7);
  await act(async () => patch.mock.calls[0][1].onError(new ApiError(409, "version_conflict", "x")));
  expect(screen.getByTestId("notes-conflict")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: /reload/i }));
  expect(screen.queryByTestId("notes-conflict")).toBeNull();
  expect(screen.getByTestId("notes-editor")).toBeTruthy();
  expect((screen.getByLabelText("editor") as HTMLTextAreaElement).value).toBe("my new notes");
  await user.click(screen.getByRole("button", { name: /^save notes$/i }));
  expect(patch.mock.calls[1][0].revision).toBe(8);
});
