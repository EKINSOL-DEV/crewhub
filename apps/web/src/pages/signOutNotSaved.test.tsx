/* CL-963: signing out while the server cannot save it. The browser is out, and the sign-in page says what was not saved; when
   the browser is still signed in, the person hears that instead of nothing. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { ToastProvider } from "../components/Toast";
import { SessionProvider, useSession } from "../state/session";
import LoginPage from "./Login";
import { SettingsProfilePage } from "./SettingsProfile";

afterEach(() => vi.unstubAllGlobals());

const answer = (status: number, body: unknown) => new Response(body === null ? null : JSON.stringify(body), { status });

function Pages() {
  const { status } = useSession();
  return status === "authed" ? <SettingsProfilePage /> : <LoginPage />;
}

async function signOut(refusal: Response, out: boolean) {
  let signedIn = true;
  vi.stubGlobal("fetch", vi.fn((url: string) => {
    if (String(url).includes("/auth/logout")) {
      signedIn = !out;
      return Promise.resolve(refusal);
    }
    if (String(url).includes("/auth/me"))
      return Promise.resolve(signedIn ? answer(200, { principal: { kind: "user", id: "reader", role: "member", displayName: "Reader" } }) : answer(401, { error: { code: "unauthenticated", message: "" } }));
    return Promise.resolve(answer(200, { needsSetup: false }));
  }));
  const view = render(
    <QueryClientProvider client={new QueryClient()}><SessionProvider><ToastProvider><MemoryRouter>
      <Routes><Route path="*" element={<Pages />} /></Routes>
    </MemoryRouter></ToastProvider></SessionProvider></QueryClientProvider>,
  );
  await act(async () => { fireEvent.click(await view.findByTestId("sign-out")); });
  return view;
}

test("signed out but not saved: the sign-in page says so", async () => {
  const view = await signOut(answer(503, { error: { code: "unavailable", message: "", detail: { reason: "signed_out_not_saved" } } }), true);
  await view.findByTestId("page-login");
  expect((await view.findByRole("alert")).textContent).toContain("change your password later: that ends all your other sessions");
});

test("signed out as usual: nothing is said", async () => {
  const view = await signOut(answer(204, null), true);
  await view.findByTestId("page-login");
  expect(view.queryByRole("alert")).toBeNull();
});

test("still signed in: the person hears it", async () => {
  const view = await signOut(answer(500, { error: { code: "internal_error", message: "Internal server error" } }), false);
  await view.findByTestId("sign-out");
  expect(view.container.ownerDocument.body.textContent).toContain("crewhub hit an unexpected error");
});
