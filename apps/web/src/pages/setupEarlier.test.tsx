/* CL-962: whoever lost their work sees this page. It says that there are copies of an earlier database, and only then. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { SessionProvider } from "../state/session";
import SetupPage from "./Setup";

afterEach(() => vi.unstubAllGlobals());

const page = (earlierCopy: string | null) => {
  vi.stubGlobal("fetch", vi.fn((url: string) => Promise.resolve(String(url).includes("/auth/me")
    ? new Response(JSON.stringify({ error: { code: "unauthenticated", message: "" } }), { status: 401 })
    : new Response(JSON.stringify({ needsSetup: true, leadChosen: true, earlierCopy })))));
  return render(<QueryClientProvider client={new QueryClient()}><SessionProvider><MemoryRouter><SetupPage /></MemoryRouter></SessionProvider></QueryClientProvider>);
};

test("it says from which day the newest copy is", async () => {
  const view = await page("2026-11-20").findByTestId("setup-earlier");
  expect(view.textContent).toBe("crewhub has copies of an earlier database on this computer, the newest from 20 November 2026. Was your work here before? Then do not set up anew: the guide says how to put a copy back.");
});

test("without an earlier copy it says nothing", async () => {
  const view = page(null);
  await view.findByLabelText("User name");
  expect(view.queryByTestId("setup-earlier")).toBeNull();
});
