/* CL-314: the access key of an external bot is on the page only after the server took its digest, and nowhere once the dialog is closed. 
   CL-853: the dialog says what that key can read; the two kinds that only read have a sentence of their own. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
const calls = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../../api/client", async (orig) => { const real = await orig<typeof import("../../api/client")>(); return { ...real, api: { ...real.api, ...calls } }; });
import { ExternalBotDialog } from "./ExternalBot";

const KEY = /chl_[\w-]{43}/;
afterEach(() => { cleanup(); vi.clearAllMocks(); });

function Page() {
  const [open, setOpen] = useState(false);
  return <><button onClick={() => setOpen(true)}>Open</button>{open ? <ExternalBotDialog onClose={() => setOpen(false)} /> : null}</>;
}

it("the key of a new bot is shown after the server took it, and is gone after closing", async () => {
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) { this.open = true; };
  calls.get.mockResolvedValue({ projects: [] });
  let taken = () => {};
  calls.post.mockImplementation((path: string) => path.endsWith("/keys") ? new Promise<void>((done) => { taken = done; }) : Promise.resolve({}));
  const cache = new QueryClient();
  render(<QueryClientProvider client={cache}><Page /></QueryClientProvider>);
  const everywhere = () => [
    document.documentElement.outerHTML, ...[...document.querySelectorAll("input, textarea")].map((f) => (f as HTMLInputElement).value), window.location.href, JSON.stringify({ ...localStorage }), JSON.stringify({ ...sessionStorage }),
    JSON.stringify([cache.getQueryCache().getAll(), cache.getMutationCache().getAll()].map((all) => all.map((one) => one.state))),
  ].join("\n");

  fireEvent.click(screen.getByText("Open"));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "some-bot" } });
  fireEvent.click(screen.getByText("Make the bot and its access key"));
  await waitFor(() => expect(calls.post).toHaveBeenCalledTimes(2));
  expect(everywhere()).not.toMatch(KEY); // sent, not answered yet

  await act(async () => { taken(); });
  const key = KEY.exec(document.body.textContent ?? "")?.[0] ?? "";
  expect(key).toMatch(KEY);
  const digest = [...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(key)))].map((b) => b.toString(16).padStart(2, "0")).join("");
  expect(calls.post).toHaveBeenLastCalledWith("/api/agents/some-bot/keys", { digest, expectViewer: false }); // the key itself is never sent

  fireEvent.click(screen.getByText("I have saved the access key, close"));
  expect(screen.queryByRole("dialog", { hidden: true })).toBeNull();
  expect(everywhere()).not.toContain(key);
  fireEvent.click(screen.getByText("Open"));
  expect(screen.getByRole("textbox")).toHaveValue("");
  expect(everywhere()).not.toContain(key);
});

it("says that a bot that writes reads the tickets of every project", () => {
  calls.get.mockResolvedValue({ projects: [] });
  render(<QueryClientProvider client={new QueryClient()}><ExternalBotDialog onClose={vi.fn()} /></QueryClientProvider>);
  const all = /can read the tickets of every project, also of a project it is not a member of/;
  expect(screen.getByText(all)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("checkbox", { name: "Read only", hidden: true }));
  expect(screen.queryByText(all)).toBeNull();
});

it("says what a bot that writes can do without a project, as long as none is chosen", async () => {
  calls.get.mockResolvedValue({ projects: [{ id: "p1", slug: "web", key: "WEB", name: "Web shop", archivedAt: null }] });
  render(<QueryClientProvider client={new QueryClient()}><ExternalBotDialog onClose={vi.fn()} /></QueryClientProvider>);
  const none = /No project is chosen\. While the project roles are on, this bot can then write only where somebody let it in\./;
  const box = (name: string) => screen.getByRole("checkbox", { name, hidden: true });
  await screen.findByText("Web shop");
  expect(screen.getByText(none)).toBeInTheDocument();
  fireEvent.click(box("Web shop"));
  expect(screen.queryByText(none)).toBeNull();
  fireEvent.click(box("Web shop"));
  expect(screen.getByText(none)).toBeInTheDocument();
  fireEvent.click(box("Read only"));
  expect(screen.queryByText(none)).toBeNull();
});
