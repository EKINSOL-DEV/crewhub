/* CL-958: the card another page asked for comes into view once, also when it comes a moment after the chat opened. */
import { render } from "@testing-library/react";
import { useRef } from "react";
import { expect, it } from "vitest";
import { useShowRequest } from "./useShowRequest";

function Chat({ wanted, cards, loading = false }: { wanted: { requestId: string } | null; cards: string[]; loading?: boolean }) {
  const body = useRef<HTMLDivElement>(null);
  useShowRequest(body, wanted, loading);
  return <><button type="button">x</button><div ref={body}>{cards.map((id) => <div key={id} tabIndex={-1} data-request={id} />)}</div></>;
}
const at = () => (document.activeElement as HTMLElement).dataset.request;

it("gives the focus to the asked card, once per question", () => {
  const wanted = { requestId: "r2" };
  const view = render(<Chat wanted={wanted} cards={["r1", "r2"]} loading />);
  expect(at()).toBeUndefined();
  view.rerender(<Chat wanted={wanted} cards={["r1"]} />);
  expect(at()).toBeUndefined();
  view.rerender(<Chat wanted={wanted} cards={["r1", "r2"]} />);
  expect(at()).toBe("r2");
  view.getByRole("button").focus();
  view.rerender(<Chat wanted={wanted} cards={["r1", "r2"]} />);
  expect(at()).toBeUndefined();
  view.rerender(<Chat wanted={{ requestId: "r2" }} cards={["r1", "r2"]} />);
  expect(at()).toBe("r2");
});
