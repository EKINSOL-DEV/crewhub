/* One node of the Automations graph (CL-496 S2): a Card variant (`card-node`) with a kind Chip, and one handle row per arrow that touches it. Arrows arrive on the left rows and leave on the right
   rows. The handles are the library's, styled by the kit (`node-handle`); in S2 they only anchor the arrows (drawing a new one is S4). */
import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import type { CSSProperties } from "react";
import { useT } from "../../../i18n";
import { Icon } from "../../Icon";
import { Button, Card, Chip } from "../../primitives";
import type { GraphNode } from "./derive";

export interface NodeData extends Record<string, unknown> {
  node: GraphNode;
  rows: number;
  /** the spare rows (the dashed handles that start a new arrow) are drawn: an admin on an active project */
  spare: boolean;
  ins: { arrow: string; from: string }[];
  outs: { arrow: string; does: string }[];
  /** a box put there with the toolbar that no automation uses: the small x removes it (CL-519) */
  onRemove?: () => void;
}
export type GraphFlowNode = Node<NodeData, "automation">;

export const inHandle = (arrow: string) => `in:${arrow}`;
export const outHandle = (arrow: string) => `out:${arrow}`;
/** the spare handles: the ones a new arrow is drawn from and to */
export const SPARE_IN = "in:new";
export const SPARE_OUT = "out:new";

export function GraphNodeView({ data, selected }: NodeProps<GraphFlowNode>) {
  const { t } = useT();
  const { node, rows, spare, ins, outs, onRemove } = data;
  return (
    <Card variant="node" data-kind={node.kind} data-selected={selected ? "" : undefined} style={{ "--rows": rows, "--dot": node.dot } as CSSProperties}>
      <div className="card-node-head">
        <span className="card-node-dot" />
        <div className="card-node-title">
          {node.title}
          <div className="card-node-hint">{node.hint}</div>
        </div>
        <Chip>{t(`automations.graph.kind.${node.kind}`)}</Chip>
        {onRemove ? <Button className="nodrag nopan" variant="ghost" size="sm" iconOnly aria-label={t("automations.graph.kept.remove", { name: node.title })} title={t("automations.graph.kept.remove", { name: node.title })} data-testid="graph-remove" icon={<Icon name="x" size="sm" />} onClick={onRemove} /> : null}
      </div>
      {ins.map((r, i) => (
        <div key={r.arrow} className="node-row" data-side="in" style={{ "--i": i } as CSSProperties}>
          <Handle type="target" position={Position.Left} id={inHandle(r.arrow)} className="node-handle" isConnectable={false} />
          <span className="node-row-text">{t("automations.graph.row.from", { name: r.from })}</span>
        </div>
      ))}
      {spare ? (
        <div className="node-row" data-side="in" data-spare style={{ "--i": ins.length } as CSSProperties}>
          <Handle type="target" position={Position.Left} id={SPARE_IN} className="node-handle" data-spare="" />
          <span className="node-row-text">{t("automations.graph.row.arrowIn")}</span>
        </div>
      ) : null}
      {outs.map((r, i) => (
        <div key={r.arrow} className="node-row" data-side="out" style={{ "--i": i } as CSSProperties}>
          <Handle type="source" position={Position.Right} id={outHandle(r.arrow)} className="node-handle" isConnectable={false} />
          <span className="node-row-text">{r.does}</span>
        </div>
      ))}
      {spare && node.kind === "moment" ? (
        <div className="node-row" data-side="out" data-spare style={{ "--i": outs.length } as CSSProperties}>
          <Handle type="source" position={Position.Right} id={SPARE_OUT} className="node-handle" data-spare="" />
          <span className="node-row-text">{t("automations.graph.row.arrowOut")}</span>
        </div>
      ) : null}
    </Card>
  );
}
