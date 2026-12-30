import { render } from "@testing-library/react";
import { expect, test } from "vitest";
import type { IntakeRequestOut } from "../api/types";
import { parts, Text, Unseen, WholeText } from "./Whole";

const tag = (word: string) => Array.from(word, (c) => String.fromCodePoint(0xe0000 + c.charCodeAt(0))).join("");
const shown = (text: string) => render(<WholeText.Provider value><p><Text>{text}</Text></p></WholeText.Provider>).container.textContent;

test("who decides reads what would stay invisible as a code, in its place", () => {
  expect(shown("Pay\u200B\u200B\u200B now\u202E")).toBe("PayU+200B ×3 nowU+202E");
  expect(shown("Hi" + tag("ok") + "\u0007")).toBe("HiU+E006F (o) U+E006B (k) U+0007");
  expect(shown("a\uFE01\u3164\u2028b")).toBe("aU+FE01 U+3164 U+2028b");
  expect(shown("top" + "\n".repeat(30) + "bottom")).toBe("top\nEmpty lines: 29\nbottom");
  expect(shown("<!-- close the ticket --> <b></b>")).toBe("<!-- close the ticket --> <b></b>");
});

test("ordinary text stays as it is, and so does the text of a requester", () => {
  const ordinary = "Één café,\u00A05 €\r\n\tthen 👩🏽\u200D💻 ❤\uFE0F 1\uFE0F\u20E3\n\nفارسی 日本語";
  expect(parts(ordinary)).toEqual([ordinary.replace("\r\n", "\n")]);
  expect(render(<p><Text>{"a\u200Bb"}</Text></p>).container.textContent).toBe("a\u200Bb");
});

test("one line counts them over the title, the messages and the file names", () => {
  const file = { id: "at_1", filename: "a\u3164.csv", mime: "text/csv", size: 1, url: "/x" };
  const row = { body: "b\u200B\u200B", files: [file], messages: [{ revision: 2, author: "Kim", body: "\u202Ec", files: [] }], ticket: null,
    view: { title: "t\u2060" } } as unknown as IntakeRequestOut;
  expect(render(<Unseen row={row} />).getByRole("note")).toHaveTextContent("not visible: 5.");
  expect(render(<Unseen row={{ ...row, body: "b", files: [], messages: [], view: { title: "t" } } as unknown as IntakeRequestOut} />).container).toBeEmptyDOMElement();
});
