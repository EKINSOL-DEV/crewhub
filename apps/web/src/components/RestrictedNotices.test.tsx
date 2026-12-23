// @vitest-environment jsdom
import { MemoryRouter } from "react-router-dom";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { IntakeNotice } from "../intake/Directory";
import type { NotifierEnv } from "../state/notifier";
import { RestrictedNotices } from "./RestrictedNotices";

let notices: IntakeNotice[] = [];
vi.mock("../intake/Directory", () => ({ useDirectory: () => ({ personId: "kim", projects: [], loading: false, notices }) }));
afterEach(cleanup);

const row = (what: IntakeNotice["what"], at: string): IntakeNotice => ({ key: "AL-5", project: "alpha", what, at });

test("what is new stays until it is marked as seen, and only later news goes to the browser", () => {
  localStorage.clear();
  const show = vi.fn();
  const env = { enabled: () => true, background: () => true, show } as unknown as NotifierEnv;
  const page = () => <MemoryRouter><RestrictedNotices navigate={vi.fn()} env={env} /></MemoryRouter>;
  notices = [row("question", "2026-12-23T10:00:00.000Z")];
  const view = render(page());
  expect(screen.getByText("There is a question for you")).toBeTruthy();
  expect(screen.getByRole("link", { name: /AL-5/ })).toHaveAttribute("href", expect.stringMatching(/requests#AL-5$/));
  expect(show).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Mark as seen" }));
  expect(screen.queryByText(/AL-5/)).toBeNull();
  notices = [row("accepted", "2026-12-23T11:00:00.000Z"), ...notices];
  view.rerender(page());
  expect(screen.getByText("Your request was accepted")).toBeTruthy();
  expect(screen.queryByText(/question/)).toBeNull();
  expect(show.mock.calls.map(([args]) => args.body)).toEqual(["Your request was accepted"]);
});
