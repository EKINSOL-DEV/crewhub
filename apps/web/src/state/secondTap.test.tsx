/* CL-960: a double tap never presses what came in the place of the button, and an honest quick tap is never lost. */
import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SECOND_MS, useSecondTap } from "./secondTap";

const pressed = vi.fn();
let there = ""; // the button that lies at the place of the first tap; jsdom has no layout
function Page() {
  useSecondTap();
  const [n, setN] = useState(0);
  const [asked, setAsked] = useState(false);
  const button = (name: string) => <button type="button" onClick={() => pressed(name)}>{name}</button>;
  return (
    <>
      <form>{button("Save")}{button("Bold")}{button("Italic")}<button type="button" data-testid="count" onClick={() => setN(n + 1)}>Votes {n}</button>
        {asked ? <button key="yes" type="button" onClick={() => pressed("Yes, delete")}>Yes, delete</button> : <button key="ask" type="button" onClick={() => setAsked(true)}>Delete</button>}</form>
      <div className="phone-bar">{button("Done")}</div>
      {button("Move")}{button("Plain")}
      <div className="sheet-dialog">{button("Backlog")}<label>Mine<input type="checkbox" onChange={() => pressed("box")} /></label></div>
    </>
  );
}
const el = (name: string) => screen.queryByRole("button", { name }) ?? screen.getByText(name);
let now = 0;
let frames: (() => void)[] | null = null; // null: every tap is followed by a frame at once
/** A press of a finger or a mouse at `ms`, by the time of the event. */
const tap = (target: string | HTMLElement, ms: number, x = 100, y = 700) => {
  now = 1000 + ms;
  for (const type of ["mousedown", "click"]) {
    const e = new MouseEvent(type, { bubbles: true, cancelable: true, detail: 1, clientX: x, clientY: y });
    Object.defineProperty(e, "timeStamp", { value: 1000 + ms });
    fireEvent(typeof target === "string" ? el(target) : target, e);
  }
};
const names = () => pressed.mock.calls.map((c) => c[0] as string);

beforeEach(() => {
  pressed.mockClear();
  frames = null;
  vi.spyOn(performance, "now").mockImplementation(() => now);
  vi.stubGlobal("requestAnimationFrame", (f: () => void) => (frames ? frames.push(f) : (f(), 0)));
  document.elementFromPoint = () => el(there);
  render(<Page />);
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  delete (document as { elementFromPoint?: unknown }).elementFromPoint;
});

it("Done came where Save had been: the second tap does nothing, a later one does", () => {
  there = "Done";
  tap("Save", 0);
  tap("Done", 40);
  tap("Done", SECOND_MS - 1);
  expect(names()).toEqual(["Save"]);
  tap("Done", SECOND_MS); // counted from the first tap, not from the refused one
  expect(names()).toEqual(["Save", "Done"]);
});

it("only the button is replaced and the form stays: the second tap does nothing", () => {
  there = "Delete";
  tap("Delete", 0);
  there = "Yes, delete";
  tap("Yes, delete", 120);
  expect(names()).toEqual([]);
  tap("Yes, delete", SECOND_MS);
  expect(names()).toEqual(["Yes, delete"]);
});

it("a sheet came under the finger, whatever opened it", () => {
  there = "Backlog";
  tap("Move", 0);
  tap("Backlog", 120, 104, 697); // a finger that shook a little
  fireEvent.touchMove(document.body);
  tap("Backlog", 300);
  expect(names()).toEqual(["Move"]);
});

it("the page stands still: the time counts from the first frame, when the new button can be seen", () => {
  there = "Done";
  frames = [];
  tap("Save", 0);
  tap("Done", 1206); // some browsers stamp a tap when it is handled
  expect(names()).toEqual(["Save"]);
  now = 1000 + 1300;
  frames.forEach((f) => f());
  tap("Done", 1300 + SECOND_MS - 1);
  expect(names()).toEqual(["Save"]);
  tap("Done", 1300 + SECOND_MS);
  expect(names()).toEqual(["Save", "Done"]);
});

it("a double tap beside a sheet closes it and does not press what lies under it", () => {
  there = "Plain";
  tap(document.querySelector<HTMLElement>(".sheet-dialog")!, 0);
  tap("Plain", 120);
  expect(names()).toEqual([]);
  tap("Plain", SECOND_MS);
  expect(names()).toEqual(["Plain"]);
});

it("two buttons beside each other, the first still there: both count, at once and after seconds", () => {
  there = "Bold";
  tap("Bold", 0);
  tap("Italic", 60, 108);
  there = "Italic";
  tap("Bold", 120, 100);
  there = "Bold";
  tap("Italic", 3000, 108);
  expect(names()).toEqual(["Bold", "Italic", "Bold", "Italic"]);
});

it("a counter tapped quickly counts every tap", () => {
  there = "Save"; // not even asked: it is the same button
  for (let i = 0; i < 5; i++) tap(screen.getByTestId("count"), i * 80);
  expect(screen.getByTestId("count")).toHaveTextContent("Votes 5");
});

it("in a sheet: a choice on another place at once, and a label with its box", () => {
  there = "Backlog";
  tap("Move", 0);
  tap("Backlog", 60, 100, 640);
  expect(names()).toEqual(["Move", "Backlog"]);
  there = "Mine";
  tap("Mine", 2000);
  expect(names()).toEqual(["Move", "Backlog", "box"]);
});

it("the keyboard is immediate, and outside forms, bars and sheets nothing changes", () => {
  there = "Done";
  tap("Save", 0);
  fireEvent.click(el("Done"), { detail: 0 });
  there = "Plain";
  tap("Move", 5000);
  tap("Plain", 5050);
  expect(names()).toEqual(["Save", "Done", "Move", "Plain"]);
});
