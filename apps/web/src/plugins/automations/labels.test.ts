/* CL-496: dragging a box gives fractional positions; two labels that land on each other must be pushed apart, never loop. */
import { describe, expect, it } from "vitest";
import { deriveGraph } from "@plugins/automations/web/graph/derive";
import { placeLabels } from "@plugins/automations/web/graph/labels";
import { draftOf } from "@plugins/automations/web/builder/draft";
import { sentenceOf } from "@plugins/automations/web/sentence";
import type { AutomationOut } from "@crewhub/plugin-sdk/pages";

describe("placeLabels", () => {
  it("terminates for fractional positions where (y + 26) - y rounds below 26", () => {
    const graph = { nodes: [], arrows: [
      { id: "a", from: "m:a", to: "w:x", automationId: "a", name: "", state: "on", step: "primary", does: "" },
      { id: "b", from: "m:b", to: "w:x", automationId: "b", name: "", state: "on", step: "primary", does: "" },
    ] } as unknown as ReturnType<typeof deriveGraph>;
    const at = (id: string) => ({ "m:a": { x: 0, y: 162.84490881162927 }, "m:b": { x: 0, y: 162.84490881162927 }, "w:x": { x: 600, y: 162.84490881162927 } })[id];
    const spots = placeLabels(graph, at); // before the fix this never returned
    expect(Math.abs(spots.get("a")!.y - spots.get("b")!.y)).toBeGreaterThanOrEqual(26 - 1e-6);
  });
});

it("the graph says of a removed agent that it was removed, and of a new one with that name that it is of this project", () => {
  const hint = (agentRemoved: AutomationOut["agentRemoved"]) => {
    const a = { id: "au_1", name: "One", state: "on", when: { type: "created" }, filters: {}, actions: [{ type: "ask", agent: "web-lead", instruction: "Look." }], deletedAt: null, agentRemoved } as unknown as AutomationOut;
    return deriveGraph((key) => key, [a]).nodes.find((n) => n.id === "w:agent-web-lead")?.hint;
  };
  expect(hint({ name: "web-lead", again: false })).toBe("automations.graph.agent.removed");
  expect(hint({ name: "web-lead", again: true })).toBe("automations.graph.agent.hint");
  expect(hint(null)).toBe("automations.graph.agent.hint");
});

describe("an action of which a part is missing or of the wrong kind", () => {
  const t = (key: string, vars?: Record<string, string | number>) => [key, ...Object.values(vars ?? {}).map(String)].join(" ");
  const types = ["add_label", "ask", "send_to", "ask_person", "add_checklist", "write_report"];
  const wrong = { label: 5, agent: 5, person: 5, question: 5, instruction: 5, title: null, items: "one" };
  it.each([...types.flatMap((type) => [{ type }, { type, ...wrong }]), { type: "unreadable" }])("never stops the list, the builder or the graph: %j", (action) => {
    const a = { id: "au_1", name: "One", state: "on", when: { type: "created" }, filters: {}, actions: [action], stopAfter: false, version: 1, deletedAt: null, unreadableActions: action.type === "unreadable" ? [0] : [] } as unknown as AutomationOut;
    expect(sentenceOf(t, a)).not.toMatch(/undefined|null/);
    for (const kept of draftOf(a).actions) if (kept.type === "add_checklist") expect(kept.items.join("")).toBe("");
    expect(deriveGraph(t, [a]).arrows).toHaveLength(1); // still there to open
  });
});
