import { focusManager } from "@tanstack/react-query";
import { expect, it, vi } from "vitest";
import { manageQueryFocus, refreshOnFocus } from "./queryFocus";

it("pauses periodic reads in an unfocused window and refreshes after a hidden tab returns", () => {
  const focus = vi.spyOn(document, "hasFocus").mockReturnValue(false);
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const restore = manageQueryFocus();
  try {
    expect(focusManager.isFocused()).toBe(false);
    focus.mockReturnValue(true);
    window.dispatchEvent(new Event("focus"));
    expect(refreshOnFocus()).toBe(false);
    expect(focusManager.isFocused()).toBe(true);
    focus.mockReturnValue(false);
    window.dispatchEvent(new Event("blur"));
    expect(focusManager.isFocused()).toBe(false);
    focus.mockReturnValue(true);
    window.dispatchEvent(new Event("focus"));
    expect(focusManager.isFocused()).toBe(true);
    expect(refreshOnFocus()).toBe(false);
    hidden.mockReturnValue(true);
    document.dispatchEvent(new Event("visibilitychange"));
    hidden.mockReturnValue(false);
    document.dispatchEvent(new Event("visibilitychange"));
    expect(refreshOnFocus()).toBe(true);
  } finally {
    restore();
    hidden.mockRestore();
    focus.mockRestore();
  }
  window.dispatchEvent(new Event("blur"));
  expect(focusManager.isFocused()).toBe(true);
});
