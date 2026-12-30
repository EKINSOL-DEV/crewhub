import { describe, expect, it } from "vitest";
import { applyFilters, EMPTY_FILTERS, hasFilters, parseFilters } from "../board/filters";
import { statusChoices, type PluginWord } from "./pluginStatus";

const PARTS: PluginWord = { id: "demo:parts", title: "Waiting for parts", on: "in_progress", color: "tangerine" };
const t = (key: string) => key;

describe("the words of plugins in a status menu", () => {
  it("stand right under the status they lie on, and one row is ticked", () => {
    const rows = statusChoices(t, { status: "in_progress", pluginStatus: PARTS }, [PARTS]);
    expect(rows.map((r) => r.value)).toEqual(["backlog", "planned", "in_progress", "demo:parts", "review", "done"]);
    expect(rows.filter((r) => r.checked).map((r) => r.value)).toEqual(["demo:parts"]);
  });

  it("the status itself takes the word off, another status says nothing about it", () => {
    const word = Object.fromEntries(statusChoices(t, { status: "in_progress", pluginStatus: PARTS }, [PARTS]).map((r) => [r.value, r.word]));
    expect(word).toEqual({ backlog: undefined, planned: undefined, in_progress: null, "demo:parts": "demo:parts", review: undefined, done: undefined });
    const plain = statusChoices(t, { status: "in_progress", pluginStatus: null }, [PARTS]);
    expect(plain.find((r) => r.checked)).toMatchObject({ value: "in_progress", word: undefined });
  });

  it("a filter on a word goes through the address of the page", () => {
    const chosen = { ...EMPTY_FILTERS, pluginStatus: ["demo:parts"] };
    expect(parseFilters(applyFilters(new URLSearchParams("tab=x"), chosen))).toEqual(chosen);
    expect(hasFilters(chosen)).toBe(true);
  });
});
