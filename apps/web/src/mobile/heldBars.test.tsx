/* CL-960: the first tap on a button after typing counts, because the bars do not come back between the press and the release. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { useRef } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { HOLD_MS, useHeldBars } from "./heldBars";

function Shell() {
  const bar = useRef<HTMLElement>(null);
  useHeldBars(bar);
  return (
    <div data-testid="shell">
      <div className="main"><textarea aria-label="text" /><input type="checkbox" aria-label="tick" /><button>Save</button></div>
      <nav ref={bar} />
    </div>
  );
}
const held = () => screen.getByTestId("shell").hasAttribute("data-bars-held");
const save = () => screen.getByRole("button", { name: "Save" });
const wait = (ms: number) => act(() => void vi.advanceTimersByTime(ms));

beforeEach(() => { vi.useFakeTimers(); render(<Shell />); });
afterEach(() => vi.useRealTimers());

it("holds from the press until the click has landed", () => {
  screen.getByRole("textbox").focus();
  expect(held()).toBe(false); // the focus alone is the rule of mobile.css
  fireEvent.pointerDown(save());
  screen.getByRole("textbox").blur();
  fireEvent.pointerUp(save());
  expect(held()).toBe(true);
  let during = false;
  save().addEventListener("click", () => { during = held(); });
  fireEvent.click(save());
  expect(during).toBe(true);
  wait(0);
  expect(held()).toBe(false);
});

it("a press without a click lets go too, and a scroll at once", () => {
  screen.getByRole("textbox").focus();
  fireEvent.pointerDown(save());
  fireEvent.pointerUp(save());
  wait(HOLD_MS - 1);
  expect(held()).toBe(true);
  wait(1);
  expect(held()).toBe(false);
  fireEvent.pointerDown(save());
  expect(held()).toBe(true);
  fireEvent.pointerCancel(save());
  expect(held()).toBe(false);
});

it("holds nothing when nobody types", () => {
  fireEvent.pointerDown(save());
  expect(held()).toBe(false);
  screen.getByRole("checkbox").focus();
  fireEvent.pointerDown(save());
  expect(held()).toBe(false);
});
