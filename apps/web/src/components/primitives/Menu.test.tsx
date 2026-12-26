/* A menu that would not be whole in sight in its place floats over the page: opening it never moves the page. */
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Menu } from "./Menu";

let behind = false; // a bar or a field covers the place under the button
const focused = vi.spyOn(HTMLElement.prototype, "focus");
beforeEach(() => {
  focused.mockClear();
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue({ left: 100, right: 300, top: 400, bottom: 440, width: 200, height: 40 } as DOMRect);
  Object.assign(document, { elementFromPoint: () => (behind ? document.body : document.querySelector('[role="menu"]')) });
});
afterEach(() => {
  vi.mocked(Element.prototype.getBoundingClientRect).mockRestore();
  Reflect.deleteProperty(document, "elementFromPoint");
});
const open = () => {
  const page = render(<div data-testid="page"><Menu trigger="more" name="Actions" items={[{ label: "Erase" }]} /></div>);
  fireEvent.click(screen.getByRole("button", { name: "Actions" }));
  return page;
};
const inPlace = () => screen.getByTestId("page").contains(screen.getByRole("menu"));

it("stays under its button when it is whole in sight there", () => {
  behind = false;
  open();
  expect(inPlace()).toBe(true);
  expect(document.activeElement).toBe(screen.getByRole("menuitem"));
});

it("floats over the page when something covers its place, each time it opens", () => {
  behind = true;
  open();
  for (let i = 0; i < 3; i++) {
    expect(inPlace()).toBe(false);
    expect(document.activeElement).toBe(screen.getByRole("menuitem"));
    fireEvent.keyDown(screen.getByRole("menuitem"), { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Actions" }));
  }
  behind = false;
  fireEvent.keyDown(screen.getByRole("menuitem"), { key: "Escape" });
  fireEvent.click(screen.getByRole("button", { name: "Actions" }));
  expect(inPlace()).toBe(true);
});

it.each([false, true])("gives the focus back to its button without moving the page (floating: %s)", (floats) => {
  behind = floats;
  open();
  fireEvent.keyDown(screen.getByRole("menuitem"), { key: "Escape" });
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "Actions" }));
  expect(focused).toHaveBeenLastCalledWith({ preventScroll: true });
});

it.each([false, true])("goes on from its button with Tab when it floats, and to it with Shift+Tab (back: %s)", (shiftKey) => {
  behind = true;
  open();
  const goesOn = fireEvent.keyDown(screen.getByRole("menuitem"), { key: "Tab", shiftKey }); // false: the browser moves no further
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "Actions" }));
  expect(goesOn).toBe(!shiftKey);
  expect(screen.queryByRole("menu")).toBeNull();
});
