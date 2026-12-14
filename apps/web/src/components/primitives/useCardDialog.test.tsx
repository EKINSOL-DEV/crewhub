/* CL-610: the one rule of the desktop dialogs: it is open while mounted, Escape asks to close, a click outside asks only when the press started there too (and only
   if `backdrop` is set), Tab wraps inside, and the opener gets the focus back. In memory (jsdom has no showModal: the hook sets the open attribute). */
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { useCardDialog } from "./useCardDialog";

afterEach(() => cleanup());

function Dialog({ onClose, backdrop }: { onClose: () => void; backdrop: boolean }) {
  const dialog = useCardDialog({ onClose, backdrop });
  return <dialog {...dialog} data-testid="d"><div data-testid="inside"><button>first</button><button>last</button></div></dialog>;
}
function Page({ onClose, backdrop }: { onClose: () => void; backdrop: boolean }) {
  const [open, setOpen] = useState(false);
  return <><button onClick={() => setOpen(true)}>opener</button>{open ? <Dialog backdrop={backdrop} onClose={() => { onClose(); setOpen(false); }} /> : null}</>;
}

const openIt = () => { act(() => screen.getByText("opener").focus()); fireEvent.click(screen.getByText("opener")); }; // a click focuses the opener in a browser; fireEvent does not

it("opens while mounted, closes on Escape, on a full click outside only, wraps Tab, and gives the opener its focus back", () => {
  const close = vi.fn();
  const { rerender } = render(<Page onClose={close} backdrop />);
  openIt();
  expect(screen.getByTestId("d")).toHaveAttribute("open");
  const tab = (shiftKey: boolean) => fireEvent.keyDown(screen.getByText(shiftKey ? "first" : "last"), { key: "Tab", shiftKey });
  act(() => screen.getByText("last").focus());
  tab(false); // Tab on the last control wraps to the first
  expect(screen.getByText("first")).toHaveFocus();
  tab(true); // Shift+Tab on the first wraps to the last
  expect(screen.getByText("last")).toHaveFocus();
  fireEvent.mouseDown(screen.getByTestId("inside")); // the press began inside: a release on the backdrop is a text selection, not a close
  fireEvent.click(screen.getByTestId("d"));
  expect(close).not.toHaveBeenCalled();
  fireEvent.mouseDown(screen.getByTestId("d")); // press and release both on the backdrop
  fireEvent.click(screen.getByTestId("d"));
  expect(close).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId("d")).toBeNull();
  expect(screen.getByText("opener")).toHaveFocus(); // gone: the opener has the focus again
  openIt();
  const cancel = new Event("cancel", { cancelable: true });
  act(() => { screen.getByTestId("d").dispatchEvent(cancel); }); // Escape: the browser's own close is prevented, onClose asks
  expect(cancel.defaultPrevented).toBe(true);
  expect(close).toHaveBeenCalledTimes(2);
  rerender(<Page onClose={close} backdrop={false} />);
  openIt();
  fireEvent.mouseDown(screen.getByTestId("d"));
  fireEvent.click(screen.getByTestId("d")); // without `backdrop` a click outside does nothing
  expect(close).toHaveBeenCalledTimes(2);
});
