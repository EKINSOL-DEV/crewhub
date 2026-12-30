import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { RestrictionPreviewResponse, UserOut } from "../../api/types";
import { RestrictionDialog } from "./RestrictionDialog";

const user: UserOut = { id: "pat", displayName: "Cached", role: "member", disabled: false, restricted: false, hasPassword: true };
const marking: RestrictionPreviewResponse = {
  kind: "marking", principalId: user.id, displayName: "Pat", disabled: false, state: "unseeded",
  projects: [], outstanding: null, hash: "a".repeat(64),
};
const conversion: RestrictionPreviewResponse = {
  ...marking, kind: "conversion",
  projects: [{ projectId: "pr_1", slug: "alpha", name: "Alpha", revision: 0, ending: [], granting: [], visible: true, firstVersion: null }],
};

// A response from an earlier server may omit the account state.
type Preview = Omit<RestrictionPreviewResponse, "disabled"> & { disabled?: boolean };
const preview = vi.fn<(id: string, callbacks: { onSuccess: (plan: Preview) => void; onSettled: () => void }) => void>();
function respond(plan: Preview) {
  preview.mockImplementationOnce((_id, callbacks) => {
    callbacks.onSuccess(plan);
    callbacks.onSettled();
  });
}
type Confirm = (body: { id: string; hash: string }, callbacks: { onSuccess: () => void; onError: (error: ApiError) => void }) => void;
const restrict = vi.fn<Confirm>();
const convert = vi.fn<Confirm>();
const toast = vi.fn();
vi.mock("../../api/users", () => ({
  useRestrictionPreview: () => ({ mutate: preview }),
  useConversionPreview: () => ({ mutate: preview }),
  useRestrict: () => ({ mutate: restrict, isPending: false }),
  useConvert: () => ({ mutate: convert, isPending: false }),
}));
vi.mock("../Toast", () => ({ useToast: () => ({ toast }) }));

afterEach(() => { cleanup(); vi.resetAllMocks(); });

function title() {
  const id = screen.getByTestId("restriction-dialog").getAttribute("aria-labelledby");
  return document.getElementById(id!);
}

it("shows the refreshed person and account state after a stale conversion and confirms only the new preview", () => {
  const updated = { ...conversion, displayName: "Pat Lee", disabled: true, hash: "b".repeat(64) };
  respond(conversion);
  respond(updated);
  convert.mockImplementationOnce((_body, callbacks) => callbacks.onError(new ApiError(409, "stale", "changed")));
  convert.mockImplementationOnce((_body, callbacks) => callbacks.onSuccess());
  const close = vi.fn();
  render(<RestrictionDialog user={{ ...user, restricted: true }} kind="conversion" onClose={close} />);
  const dialog = screen.getByTestId("restriction-dialog");
  expect(title()).toHaveTextContent("Convert Pat back");
  expect(dialog).toHaveTextContent("Projects they will see again");
  fireEvent.click(screen.getByTestId("restriction-go"));
  expect(convert.mock.calls[0]![0]).toEqual({ id: user.id, hash: conversion.hash });
  expect(toast).not.toHaveBeenCalled();
  expect(close).not.toHaveBeenCalled();
  expect(screen.getByTestId("restriction-error")).toHaveTextContent("Something changed");
  expect(title()).toHaveTextContent("Convert Pat Lee back");
  expect(dialog).toHaveTextContent("cannot sign in");
  expect(dialog).toHaveTextContent("all projects (1) only if you enable the account again");
  expect(dialog).not.toHaveTextContent("Projects they will see again");
  expect(dialog).not.toHaveTextContent("they read and work");
  fireEvent.click(screen.getByTestId("restriction-go"));
  expect(convert.mock.calls[1]![0]).toEqual({ id: user.id, hash: updated.hash });
  expect(toast).toHaveBeenCalledWith("Pat Lee is an ordinary person again");
  expect(close).toHaveBeenCalledTimes(1);
});

it("names the projects without a first version of their roles before a conversion, and only those", () => {
  const project = conversion.projects[0]!;
  respond({ ...conversion, state: "seeded", projects: [{ ...project, firstVersion: true }, { ...project, projectId: "pr_2", name: "Beta", firstVersion: false }] });
  render(<RestrictionDialog user={{ ...user, restricted: true }} kind="conversion" onClose={vi.fn()} />);
  expect(screen.getByTestId("restriction-no-first-version")).toHaveTextContent(/they can do nothing there while the roles are on: Beta$/);
});

it.each([
  ["unseeded", /^They become an ordinary person again: they read and work in every project as other members do\.$/],
  ["seeded", /They get no role back, so once the roles are on they can only read in the projects that exist today, until an admin gives them a role there\.$/],
  ["active", /can read every project\. They get no role back: to work in a project that exists today, they need a role there from an admin\.$/],
] as const)("says what converting back gives when the roles are %s", (state, words) => {
  respond({ ...conversion, state });
  render(<RestrictionDialog user={{ ...user, restricted: true }} kind="conversion" onClose={vi.fn()} />);
  expect(screen.getByText(words)).toBeInTheDocument();
});

it("says nothing about missing roles before the roles are filled in for the first time", () => {
  respond(conversion);
  render(<RestrictionDialog user={{ ...user, restricted: true }} kind="conversion" onClose={vi.fn()} />);
  expect(screen.queryByTestId("restriction-no-first-version")).toBeNull();
});

it.each([true, false])("describes marking from the preview even when the cached disabled flag disagrees (%s)", (disabled) => {
  respond({ ...marking, disabled });
  restrict.mockImplementationOnce((_body, callbacks) => callbacks.onSuccess());
  render(<RestrictionDialog user={{ ...user, disabled: !disabled }} kind="marking" onClose={vi.fn()} />);
  const dialog = screen.getByTestId("restriction-dialog");
  expect(title()).toHaveTextContent("Restrict Pat");
  expect(dialog).toHaveTextContent(disabled ? "cannot sign in" : "can sign in");
  expect(dialog).not.toHaveTextContent(disabled ? "can sign in" : "cannot sign in");
  fireEvent.click(screen.getByTestId("restriction-go"));
  expect(restrict.mock.calls[0]![0]).toEqual({ id: user.id, hash: marking.hash });
  expect(toast).toHaveBeenCalledWith("Pat is restricted");
});

it.each([{ principalId: "other" }, { kind: "conversion" as const }, { disabled: undefined }])("refuses a mismatched or incomplete preview (%o)", (change) => {
  respond({ ...marking, ...change, displayName: "Unrelated" });
  render(<RestrictionDialog user={user} kind="marking" onClose={vi.fn()} />);
  expect(screen.getByTestId("restriction-error")).toHaveTextContent("That did not work.");
  expect(screen.getByTestId("restriction-dialog")).not.toHaveTextContent("Unrelated");
  expect(screen.queryByTestId("restriction-plan")).toBeNull();
  expect(screen.getByTestId("restriction-go")).toBeDisabled();
  fireEvent.click(screen.getByTestId("restriction-go"));
  expect(restrict).not.toHaveBeenCalled();
  expect(convert).not.toHaveBeenCalled();
});
