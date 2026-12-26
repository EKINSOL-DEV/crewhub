/* CL-681: the base toast shows the server's sentence for a NEW name that looks like a key (reason `name_key_like`) and for
   nothing else: a report, a DM, an agent label and the audit (reason `key_like`) keep the generic sentence they showed before. */
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

vi.mock("../i18n", async () => {
  const dict = {
    ...((await import("../i18n/en/common")).default as Record<string, string>),
    ...((await import("../i18n/en/enums")).default as Record<string, string>),
  };
  return { useT: () => ({ t: (k: string) => dict[k] ?? k }) };
});

import { api as http, ApiError } from "../api/client";
import enums from "../i18n/en/enums";
import { ToastProvider, useToast } from "./Toast";

afterEach(cleanup);

function shown(err: unknown): string {
  let api: ReturnType<typeof useToast> | null = null;
  function Grab() {
    api = useToast();
    return null;
  }
  render(<ToastProvider><Grab /></ToastProvider>);
  act(() => api!.toastError(err));
  const text = screen.getByRole("status").textContent ?? "";
  cleanup();
  return text;
}

const refusal = (message: string, detail: Record<string, unknown>) => new ApiError(400, "validation_error", message, detail);

it("shows the generic sentence for every key_like refusal, as before, and the server's sentence only for a new name", () => {
  const generic = (enums as Record<string, string>)["error.validation_error"];
  expect(generic).toBeTruthy();
  const before = [
    refusal("The summary looks like a key", { field: "summary", reason: "key_like" }), // a report
    refusal("The message looks like a key", { reason: "key_like" }), // a DM
    refusal("The label looks like a key", { field: "label", reason: "key_like" }), // an agent label
    refusal("A value looks like a key: nothing was changed", { field: "evidence", reason: "key_like" }), // the audit
  ];
  for (const err of before) {
    const text = shown(err);
    expect(text).toContain(generic);
    expect(text).not.toContain(err.message);
  }
  const sentence = "This name is 32 characters that mix letters and digits, which looks like a secret, and a name that looks like a key is refused: choose a shorter or another name.";
  expect(shown(refusal(sentence, { field: "name", reason: "name_key_like" }))).toContain(sentence);
});

it("shows the server's sentence for a lead start no computer can claim (CL-731), and the generic one for every other conflict", () => {
  const generic = (enums as Record<string, string>)["error.conflict"];
  expect(generic).toBeTruthy();
  const sentence = `The folder of project alpha is on a computer that cannot start leads ("deploy-folders"): choose the computer in the project's General settings`;
  expect(shown(new ApiError(409, "conflict", sentence, { reason: "no_claiming_host", project: "alpha" }))).toContain(sentence);
  const other = new ApiError(409, "conflict", "Something else conflicts", { reason: "other" });
  const text = shown(other);
  expect(text).toContain(generic);
  expect(text).not.toContain(other.message);
});

it("says that a change is done but not in the history, only when the server says so", async () => {
  const answer = vi.fn();
  vi.stubGlobal("fetch", answer);
  render(<ToastProvider><p /></ToastProvider>);
  answer.mockResolvedValue(new Response(null, { status: 204 }));
  await act(() => http.post("/api/x"));
  expect(screen.getByRole("status").textContent).toBe("");
  answer.mockResolvedValue(new Response(null, { status: 204, headers: { "X-Crewhub-Not-In-History": "1" } }));
  await act(() => http.post("/api/x"));
  expect(screen.getByRole("status")).toHaveTextContent("It is done, but crewhub could not write it in the history.");
  vi.unstubAllGlobals();
});
