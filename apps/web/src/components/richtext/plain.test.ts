import { expect, it } from "vitest";
import { plainWords } from "./plain";

const text = (s: string, href?: string) => ({ type: "text", text: s, ...(href ? { marks: [{ type: "link", attrs: { href } }] } : {}) });
const p = (...content: object[]) => ({ type: "paragraph", content });

it("keeps every word, the lines, the marks of a list and the address of a link", () => {
  const item = (s: string, attrs?: object) => ({ type: "listItem", attrs, content: [p(text(s))] });
  const doc = { type: "doc", content: [
    p(text("One "), text("two", "https://example.com/a"), { type: "hardBreak" }, text("https://example.com", "https://example.com")),
    { type: "bulletList", content: [item("a"), item("b")] },
    { type: "orderedList", attrs: { start: 3 }, content: [item("c")] },
    { type: "taskList", content: [item("d", { checked: true }), item("e")] },
    { type: "codeBlock", content: [text("x = 1\ny = 2")] },
    { type: "table", content: [{ type: "tableRow", content: [{ type: "tableCell", content: [p(text("f"))] }, { type: "tableCell", content: [p(text("g"))] }] }] },
  ] };
  expect(plainWords(doc)).toBe("One two (https://example.com/a)\nhttps://example.com\n- a\n- b\n3. c\n[x] d\n[ ] e\nx = 1\ny = 2\nf\tg");
});
