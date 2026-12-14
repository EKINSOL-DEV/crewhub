/* One arrow of the Automations graph (CL-496 S2): an automation's step. The line is drawn by the library and classed by the kit (`graph-edge`, the state and the step as data attributes);
   its label is a Chip variant that is a button (`Chip.Edge`) and opens the automation in the side panel. */
import { BaseEdge, EdgeLabelRenderer, getBezierPath, type Edge, type EdgeProps } from "@xyflow/react";
import { useT } from "../../../i18n";
import { Chip } from "../../primitives";
import type { GraphArrow } from "./derive";

export interface EdgeData extends Record<string, unknown> {
  arrow: GraphArrow;
  selected: boolean;
  master: "on" | "off";
  onOpen: (automationId: string) => void;
  /** where the label sits (flow coordinates), from `placeLabels`; without it the library's midpoint */
  label?: { x: number; y: number };
}
export type GraphFlowEdge = Edge<EdgeData, "automation">;

/* the arrowheads (`graph-arrowhead`), defined once per graph and pointed at by id */
export const MARKER = { on: "chl-arrow-on", draft: "chl-arrow-draft", selected: "chl-arrow-selected" } as const;

export function GraphMarkers() {
  return (
    <svg className="graph-markers" aria-hidden="true" width="0" height="0">
      <defs>
        {(["on", "draft", "selected"] as const).map((k) => (
          <marker key={k} id={MARKER[k]} viewBox="0 0 10 10" refX="9" refY="5" markerWidth={k === "selected" ? 11 : 9} markerHeight={k === "selected" ? 11 : 9} orient="auto" markerUnits="userSpaceOnUse">
            <path className="graph-arrowhead" data-state={k === "draft" ? "draft" : "on"} data-selected={k === "selected" ? "" : undefined} d="M0,1 L10,5 L0,9 z" />
          </marker>
        ))}
      </defs>
    </svg>
  );
}

export function GraphEdgeView({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data }: EdgeProps<GraphFlowEdge>) {
  const { t } = useT();
  if (!data) return null;
  const { arrow, selected, master, onOpen } = data;
  const [path, midX, midY] = getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition });
  const labelX = data.label?.x ?? midX;
  const labelY = data.label?.y ?? midY;
  const warm = arrow.state === "draft" || arrow.state === "proposed";
  const marker = selected ? MARKER.selected : warm ? MARKER.draft : MARKER.on;
  const state = t(`automations.state.${arrow.state}`);
  const secondary = arrow.step === "secondary";
  return (
    <>
      <BaseEdge id={id} path={path} className="graph-edge" markerEnd={`url(#${marker})`} interactionWidth={16}
        data-state={arrow.state} data-step={arrow.step} data-selected={selected ? "" : undefined} data-master={master} />
      <EdgeLabelRenderer>
        <Chip.Edge className="nodrag nopan" state={arrow.state} step={arrow.step} selected={selected} master={master} stateLabel={secondary ? undefined : state}
          style={{ left: labelX, top: labelY, pointerEvents: "all", zIndex: selected ? 2 : undefined }} aria-pressed={selected} aria-label={t("automations.graph.edge.label", { name: arrow.name, state })}
          title={arrow.does} onClick={() => onOpen(arrow.automationId)}>
          {secondary ? t("automations.graph.then", { does: arrow.does }) : arrow.name}
        </Chip.Edge>
      </EdgeLabelRenderer>
    </>
  );
}
