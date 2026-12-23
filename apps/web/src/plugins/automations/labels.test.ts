/* CL-496: dragging a box gives fractional positions; two labels that land on each other must be pushed apart, never loop. */
import { describe, expect, it } from "vitest";
import { deriveGraph } from "@plugins/automations/web/graph/derive";
import { placeLabels } from "@plugins/automations/web/graph/labels";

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
