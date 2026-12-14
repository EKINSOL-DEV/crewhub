/* The Automations tab as a node graph (CL-496 S2). LAZY: the library and its CSS load only when this tab is open on a desktop screen (the page imports this file with React.lazy; the phone keeps the list).
   The graph is a view of the automations (`deriveGraph`); the only thing stored is where the nodes sit (`/automations/layout`: an admin saves on drop, a member reads). A click on an arrow opens that
   automation in the side panel, which hosts the existing builder: nothing saves except through its Save. */
import { applyNodeChanges, getViewportForBounds, MiniMap, type Connection, type OnConnectEnd, ReactFlow, ReactFlowProvider, useReactFlow, useStore, type NodeChange, type OnNodeDrag } from "@xyflow/react";
import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useProjectLeads } from "../../../api/agents";
import { api } from "../../../api/client";
import type { AutomationLayoutOut, AutomationLayoutResponse, AutomationOut } from "../../../api/types";
import { useT } from "../../../i18n";
import { Icon } from "../../Icon";
import { useToast } from "../../Toast";
import { Button } from "../../primitives";
import { useProjectLabels } from "../../../api/labels";
import type { Draft } from "../builder/draft";
import { automationLayoutPath, layoutKey, putAutomationLayout, useAutomationLayout, useProjectDrafts } from "../../../api/automations";
import { isConflict } from "../../../api/errors";
import { agentNodeId, deriveGraph, labelNodeId, rowsOf, type KeptLookup } from "./derive";
import { GraphToolbar } from "./GraphToolbar";
import { GraphEdgeView, GraphMarkers, type GraphFlowEdge } from "./GraphEdgeView";
import { join } from "./connection";
import { GraphNodeView, inHandle, outHandle, SPARE_IN, SPARE_OUT, type GraphFlowNode } from "./GraphNodeView";
import { GraphPanel, ProposalPanel } from "./GraphPanel";
import { placeLabels } from "./labels";
import { freeSpot, keptIdsOf, keptKey, KEPT, MAX_NODES, NODE_W, nodeHeight, placeNodes, rowCount, type Points } from "./layout";
import "@xyflow/react/dist/base.css";
import "./graph.css";

const nodeTypes = { automation: GraphNodeView };
const edgeTypes = { automation: GraphEdgeView };
const SAVE_DELAY_MS = 800;
/* The graph is never fitted smaller than this: text stays readable and the person pans instead. A graph that fits at a larger zoom is fitted as it is. */
const MIN_FIT_ZOOM = 0.8;
const FIT_PAD = 24;
/* the toolbar covers the top of the canvas: a box put there is placed below it */
const TOOLBAR_H = 64;

interface Props {
  slug: string;
  /** every automation of the project, in any state; the lead's open proposals are in it too */
  automations: AutomationOut[];
  /** the project's On/Off switch: off lowers the whole graph, which stays readable and clickable */
  enabled: boolean;
  /** an admin on an active project: the one who saves the layout */
  writable: boolean;
  /** what the panel shows for a lead's proposal */
  renderProposal: (p: AutomationOut, close: () => void) => ReactNode;
}

export default function AutomationsGraph(props: Props) {
  const { t } = useT();
  const layout = useAutomationLayout(props.slug);
  if (layout.isError) return <p role="alert">{t("automations.graph.loadError")}</p>;
  if (!layout.data) return <p role="status">{t("common.loading")}</p>;
  return <ReactFlowProvider><GraphView {...props} saved={layout.data.layout} /></ReactFlowProvider>;
}

function GraphView({ slug, automations, enabled, writable, renderProposal, saved }: Props & { saved: AutomationLayoutOut }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const qc = useQueryClient();
  const flow = useReactFlow();
  /* CL-519: the boxes put on the graph with the toolbar. Each is kept in the layout under `k:<node id>` until its x removes it. */
  const [keptIds, setKeptIds] = useState<string[]>(() => keptIdsOf(saved.nodes));
  const keptSet = useRef(new Set(keptIds));
  keptSet.current = new Set(keptIds);
  const slot = (id: string) => (keptSet.current.has(id) ? keptKey(id) : id); // the key of a node's position in the layout
  const agents = useProjectLeads(slug, writable);
  const labelsQ = useProjectLabels(slug, 60_000);
  const lookup = useMemo<KeptLookup>(() => ({ agents, labels: labelsQ.data?.labels ?? [] }), [agents, labelsQ.data]);
  const graph = useMemo(() => deriveGraph(t, automations, keptIds, lookup), [t, automations, keptIds, lookup]);
  const [selected, setSelected] = useState<string | null>(null); // an automation (its arrows are drawn coral, its panel is open)
  const [node, setNode] = useState<string | null>(null); // a node: the arrows that touch it are drawn coral
  const [drawn, setDrawn] = useState<{ from: string; to: string; seed: Draft } | null>(null); // an arrow just drawn: its draft is open in the panel, and only the builder's Save makes it real
  const [hint, setHint] = useState<string | null>(null); // why a drop did nothing, one line
  const [creating, setCreating] = useState(false); // the panel holds a blank draft: nothing is saved until the builder's Save
  const dirty = useRef(false);
  const width = useStore((st) => st.width);
  const height = useStore((st) => st.height);

  /* positions: the saved ones, plus a computed one for a node that has none, placed ONCE and kept (never recomputed when the automations change) */
  const points = useRef<Points>(saved.nodes);
  const version = useRef(saved.version);
  const moved = useRef(new Set<string>());
  const removed = useRef(new Set<string>()); // layout keys of kept boxes taken off since the last save
  const removeRef = useRef<(id: string) => void>(() => {});
  const build = useCallback((prev: GraphFlowNode[]): GraphFlowNode[] => {
    const known: Points = {};
    for (const n of graph.nodes) if (points.current[slot(n.id)]) known[n.id] = points.current[slot(n.id)];
    const placed = placeNodes(graph, known);
    for (const n of graph.nodes) if (!known[n.id]) points.current = { ...points.current, [slot(n.id)]: placed[n.id] };
    const old = new Map(prev.map((n) => [n.id, n]));
    return graph.nodes.map((n) => {
      const { ins, outs } = rowsOf(graph, n.id);
      const title = (id: string) => graph.nodes.find((x) => x.id === id)?.title ?? "";
      const alone = n.kept === true && ins.length === 0 && outs.length === 0; // a kept box nothing is drawn to: the person may remove it
      return {
        ...old.get(n.id), id: n.id, type: "automation" as const, position: old.get(n.id)?.dragging ? old.get(n.id)!.position : points.current[slot(n.id)],
        data: {
          node: alone ? { ...n, hint: t("automations.graph.kept.hint") } : n, rows: writable ? rowCount(graph, n.id) : Math.max(1, ins.length, outs.length), spare: writable,
          ins: ins.map((r) => ({ arrow: r.id, from: title(r.from) })), outs: outs.map((r) => ({ arrow: r.id, does: r.does })), onRemove: alone && writable ? () => removeRef.current(n.id) : undefined,
        },
      };
    });
  }, [graph, writable, t]); // eslint-disable-line react-hooks/exhaustive-deps -- `slot` reads a ref
  const [nodes, setNodes] = useState<GraphFlowNode[]>(() => build([]));
  useEffect(() => setNodes((prev) => build(prev)), [build]);

  /* where a set of nodes sits, from what we know of them (the saved or computed position and the kit's size), so it works before the library has measured anything */
  const boundsOf = useCallback((ids: string[]) => {
    const rects = ids.filter((id) => points.current[slot(id)]).map((id) => ({ x: points.current[slot(id)].x, y: points.current[slot(id)].y, w: NODE_W, h: nodeHeight(rowCount(graph, id)) }));
    if (rects.length === 0) return null;
    const x = Math.min(...rects.map((r) => r.x)), y = Math.min(...rects.map((r) => r.y));
    return { x, y, width: Math.max(...rects.map((r) => r.x + r.w)) - x, height: Math.max(...rects.map((r) => r.y + r.h)) - y };
  }, [graph]); // eslint-disable-line react-hooks/exhaustive-deps -- `slot` reads a ref
  const fit = useCallback((duration = 0) => {
    const b = boundsOf(graph.nodes.map((n) => n.id));
    if (!b || width === 0 || height === 0) return;
    /* CL-518: the toolbar lies over the top of the canvas, so the boxes are fitted into the part below it */
    const natural = getViewportForBounds(b, width, height - TOOLBAR_H, 0.1, 1, 0.1);
    void flow.setViewport(natural.zoom >= MIN_FIT_ZOOM ? { ...natural, y: natural.y + TOOLBAR_H } : { x: FIT_PAD - b.x * MIN_FIT_ZOOM, y: TOOLBAR_H + FIT_PAD - b.y * MIN_FIT_ZOOM, zoom: MIN_FIT_ZOOM }, { duration });
  }, [boundsOf, graph, width, height, flow]);
  const fitted = useRef(false);
  useEffect(() => {
    if (fitted.current || width === 0 || height === 0 || graph.nodes.length === 0) return;
    fitted.current = true;
    fit();
  }, [fit, width, height, graph]);

  const spots = useMemo(() => placeLabels(graph, (id) => nodes.find((n) => n.id === id)?.position), [graph, nodes]);
  const edges = useMemo<GraphFlowEdge[]>(() => [...graph.arrows.map((arrow) => ({
    id: arrow.id, type: "automation" as const, source: arrow.from, target: arrow.to, sourceHandle: outHandle(arrow.id), targetHandle: inHandle(arrow.id),
    data: { arrow, selected: arrow.automationId === selected || arrow.from === node || arrow.to === node, master: enabled ? "on" as const : "off" as const, label: spots.get(arrow.id), onOpen: (id: string) => { if (closeRef.current()) { setNode(null); setSelected(id); } } },
  })), ...(drawn ? [{
    id: "draft:new", type: "automation" as const, source: drawn.from, target: drawn.to, sourceHandle: SPARE_OUT, targetHandle: SPARE_IN,
    data: { arrow: { id: "draft:new", automationId: "", from: drawn.from, to: drawn.to, name: t("automations.graph.new"), state: "draft" as const, step: "primary" as const, does: "" }, selected: true, master: "on" as const, onOpen: () => {} },
  }] : [])], [graph, selected, node, enabled, spots, drawn, t]);

  /* save on drop, not on drag: one PUT a moment after the last drop, one in flight; a conflict takes the other admin's positions and keeps only the nodes this person moved */
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const busy = useRef(false);
  const again = useRef(false);
  const flush = useCallback(async () => {
    if (busy.current) { again.current = true; return; }
    busy.current = true;
    try {
      for (let attempt = 0; attempt < 2; attempt++) {
        /* a derived node's position, and every kept box's (also one nothing is drawn to); positions of nodes that are gone are dropped */
        const ids = new Set(graph.nodes.map((n) => n.id));
        const body = { nodes: Object.fromEntries(Object.entries(points.current).filter(([key]) => (key.startsWith(KEPT) ? keptSet.current.has(key.slice(KEPT.length)) : ids.has(key) && !keptSet.current.has(key)))), version: version.current };
        try {
          const res = await putAutomationLayout(slug, body);
          version.current = res.layout.version;
          qc.setQueryData(layoutKey(slug), res);
          moved.current.clear();
          removed.current.clear();
          return;
        } catch (e) {
          if (!isConflict(e) || attempt === 1) throw e;
          const theirs = await qc.fetchQuery({ queryKey: layoutKey(slug), queryFn: () => api.get<AutomationLayoutResponse>(automationLayoutPath(slug)), staleTime: 0 });
          version.current = theirs.layout.version;
          const mine = Object.fromEntries([...moved.current].filter((key) => points.current[key]).map((key) => [key, points.current[key]]));
          const merged: Points = { ...theirs.layout.nodes, ...mine };
          for (const key of removed.current) delete merged[key];
          points.current = merged;
          keptSet.current = new Set(keptIdsOf(merged));
          setKeptIds([...keptSet.current]);
          setNodes((prev) => build(prev));
        }
      }
    } catch (e) {
      toastError(e);
    } finally {
      busy.current = false;
      if (again.current) { again.current = false; void flush(); }
    }
  }, [graph, slug, qc, build, toastError]);
  useEffect(() => () => clearTimeout(timer.current), []);

  const onNodesChange = useCallback((changes: NodeChange<GraphFlowNode>[]) => setNodes((prev) => applyNodeChanges(changes, prev)), []);
  const onDragStop: OnNodeDrag<GraphFlowNode> = (_e, n) => {
    points.current = { ...points.current, [slot(n.id)]: { x: Math.round(n.position.x), y: Math.round(n.position.y) } };
    if (!writable) return;
    moved.current.add(slot(n.id));
    clearTimeout(timer.current);
    timer.current = setTimeout(() => void flush(), SAVE_DELAY_MS);
  };
  /* CL-519: the toolbar puts a box on the graph, kept and saved with the layout (the same debounced PUT as a drop), and selects it; a box already there is only selected. */
  const pick = useRef<string | null>(null);
  const skipFit = useRef(false);
  const saveSoon = () => {
    clearTimeout(timer.current);
    timer.current = setTimeout(() => void flush(), SAVE_DELAY_MS);
  };
  const addNode = (id: string) => {
    if (!writable) return;
    if (!graph.nodes.some((n) => n.id === id)) {
      if (Object.keys(points.current).length >= MAX_NODES) return void toast(t("automations.graph.toolbar.full", { n: MAX_NODES }));
      const vp = flow.getViewport();
      const view = { x: (FIT_PAD - vp.x) / vp.zoom, y: (TOOLBAR_H - vp.y) / vp.zoom, width: (width - 2 * FIT_PAD) / vp.zoom, height: (height - TOOLBAR_H - FIT_PAD) / vp.zoom };
      const taken = graph.nodes.filter((n) => points.current[slot(n.id)]).map((n) => ({ ...points.current[slot(n.id)], h: nodeHeight(rowCount(graph, n.id)) }));
      points.current = { ...points.current, [keptKey(id)]: freeSpot(view, nodeHeight(1), taken) };
      keptSet.current = new Set([...keptSet.current, id]);
      setKeptIds([...keptSet.current]);
      moved.current.add(keptKey(id));
      removed.current.delete(keptKey(id));
      skipFit.current = true; // the box lands in view: no refit under the person's hands
      saveSoon();
    }
    pick.current = id;
    setNodes((prev) => [...prev]); // a node that was already there is selected by the effect below too
  };
  const removeNode = (id: string) => {
    const key = keptKey(id);
    const rest = { ...points.current };
    delete rest[key];
    points.current = rest;
    keptSet.current = new Set([...keptSet.current].filter((x) => x !== id));
    setKeptIds([...keptSet.current]);
    removed.current.add(key);
    moved.current.delete(key);
    saveSoon();
  };
  removeRef.current = removeNode;
  useEffect(() => {
    const id = pick.current;
    if (!id || !nodes.some((n) => n.id === id)) return;
    pick.current = null;
    setNodes((prev) => prev.map((n) => (n.selected === (n.id === id) ? n : { ...n, selected: n.id === id })));
    const p = points.current[slot(id)];
    if (!p) return;
    const vp = flow.getViewport();
    const h = nodeHeight(rowCount(graph, id));
    const inView = p.x * vp.zoom + vp.x >= 0 && (p.x + NODE_W) * vp.zoom + vp.x <= width && p.y * vp.zoom + vp.y >= TOOLBAR_H && (p.y + h) * vp.zoom + vp.y <= height;
    if (!inView) void flow.setCenter(p.x + NODE_W / 2, p.y + h / 2, { zoom: vp.zoom, duration: 200 });
  }, [nodes]); // eslint-disable-line react-hooks/exhaustive-deps -- runs once per pick, when the box is on the canvas
  const startNew = () => {
    if (!close()) return;
    setNode(null);
    setCreating(true);
  };
  const resetLayout = () => {
    if (!writable) return;
    points.current = {};
    moved.current.clear();
    removed.current.clear();
    setNodes((prev) => build(prev)); // every node, the kept boxes too, is placed again; the kept boxes stay
    clearTimeout(timer.current);
    void flush().then(() => fit(200));
  };

  /* the panel: closes on the empty canvas; an edited, unsaved form asks first */
  const close = useCallback(() => {
    if (dirty.current && !window.confirm(t("automations.graph.discard"))) return false;
    setSelected(null);
    setCreating(false);
    setDrawn(null);
    return true;
  }, [t]);
  const closeRef = useRef(close);
  useEffect(() => { closeRef.current = close; }, [close]);
  const shut = useCallback(() => { setSelected(null); setCreating(false); setDrawn(null); }, []);
  const onDirty = useCallback((d: boolean) => { dirty.current = d; }, []);
  /* drawing: from a Moment's spare "arrow out" to a spare "arrow in" (§5); a drop that cannot join says why in one line, and nothing is made */
  const kindOf = useCallback((id: string | null | undefined) => nodes.find((n) => n.id === id)?.data.node, [nodes]);
  const isValidConnection = useCallback((c: Connection | { source: string; target: string; sourceHandle?: string | null; targetHandle?: string | null }) => {
    const from = kindOf(c.source);
    return c.sourceHandle === SPARE_OUT && c.targetHandle === SPARE_IN && from !== undefined && "draft" in join(from, kindOf(c.target));
  }, [kindOf]);
  const onConnect = useCallback((c: Connection) => {
    const from = kindOf(c.source);
    const made = from ? join(from, kindOf(c.target)) : null;
    if (!made || !("draft" in made) || !closeRef.current()) return;
    setNode(null);
    setHint(null);
    setDrawn({ from: c.source, to: c.target, seed: made.draft });
  }, [kindOf]);
  const onConnectEnd: OnConnectEnd = useCallback((_e, state) => {
    if (state.isValid) return;
    const from = state.fromNode ? kindOf(state.fromNode.id) : undefined;
    const to = state.toNode ? kindOf(state.toNode.id) : undefined;
    const made = from ? join(from, to) : { why: "automations.graph.why.nowhere" };
    setHint("why" in made ? made.why : "automations.graph.why.handle");
  }, [kindOf]);
  useEffect(() => {
    if (!hint) return;
    const timer = setTimeout(() => setHint(null), 5000);
    return () => clearTimeout(timer);
  }, [hint]);
  const open = automations.find((a) => a.id === selected) ?? null;
  const proposal = open?.state === "proposed" ? open : null;
  /* a project of a type with a template that is not installed yet: the card above the graph offers it, and the empty start says so */
  const drafts = useProjectDrafts(slug, writable);
  const templateOffered = writable && (drafts.data?.drafts ?? []).some((d) => !d.installed);
  /* a node that appears after the first view (a new automation) is not off-screen somewhere: the graph is fitted again when the number of nodes grows */
  const count = useRef(graph.nodes.length);
  useEffect(() => {
    const grew = graph.nodes.length > count.current;
    count.current = graph.nodes.length;
    const own = skipFit.current; // a box put there with the toolbar is already placed in view
    skipFit.current = false;
    if (grew && fitted.current && !own) { const timer = setTimeout(() => fit(200), 80); return () => clearTimeout(timer); }
  }, [graph, fit]);
  /* Opening the panel keeps the zoom. The canvas gets narrower, so if the selected automation's arrows are no longer in view they are panned into the middle of what is left. */
  const openId = open?.id ?? null;
  useEffect(() => {
    if (!openId) return;
    const timer = setTimeout(() => {
      const ids = new Set<string>();
      for (const r of graph.arrows) if (r.automationId === openId) { ids.add(r.from); ids.add(r.to); }
      const b = boundsOf([...ids]);
      if (!b) return;
      const vp = flow.getViewport();
      const left = b.x * vp.zoom + vp.x, right = (b.x + b.width) * vp.zoom + vp.x, top = b.y * vp.zoom + vp.y, bottom = (b.y + b.height) * vp.zoom + vp.y;
      const inView = left >= FIT_PAD && right <= width - FIT_PAD && top >= FIT_PAD && bottom <= height - FIT_PAD;
      if (!inView) void flow.setCenter(b.x + b.width / 2, b.y + b.height / 2, { zoom: vp.zoom, duration: 200 });
    }, 80);
    return () => clearTimeout(timer);
  }, [openId]); // eslint-disable-line react-hooks/exhaustive-deps -- only a new selection pans; a re-render or a resize must not move the view under the person's hands

  return (
    <div className="graph-host" data-testid="automations-graph">
      <div className="graph">
        <div className="graph-canvas">
          <GraphMarkers />
          <ReactFlow<GraphFlowNode, GraphFlowEdge> nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes} onNodesChange={onNodesChange} onNodeDragStop={onDragStop}
            onNodeClick={(_e, n) => { if (close()) setNode(n.id); }} onPaneClick={() => { if (close()) setNode(null); }}
            nodesConnectable={writable} isValidConnection={isValidConnection} onConnect={onConnect} onConnectEnd={onConnectEnd} connectionLineStyle={{ stroke: "var(--accent-strong)", strokeWidth: 2 }} minZoom={0.3} maxZoom={1.5} attributionPosition="bottom-center" aria-label={t("automations.graph.label")}>
            {nodes.length > 0 ? <MiniMap className="graph-minimap" pannable zoomable nodeComponent={MiniNode} bgColor="var(--surface)" maskColor="color-mix(in srgb, var(--scrim) 12%, transparent)" /> : null}
            <Controls onFit={() => fit(200)} onReset={writable && Object.keys(saved.nodes).length > 0 ? resetLayout : undefined} />
          </ReactFlow>
          {graph.nodes.length === 0 && !creating ? (
            <div className="empty graph-empty" data-testid="graph-empty">
              <span className="empty-icon"><Icon name="route" /></span>
              <div className="empty-title">{t("automations.graph.empty.title")}</div>
              <div className="empty-text">{t(!writable ? "automations.graph.empty.readOnly" : templateOffered ? "automations.graph.empty.template" : "automations.graph.empty.text")}</div>
            </div>
          ) : null}
          {writable ? (
            <GraphToolbar
              agents={agents.map((a) => ({ id: agentNodeId(a.id), label: a.label })).filter((a) => keptKey(a.id).length <= 64)}
              labels={(labelsQ.data?.labels ?? []).map((l) => ({ id: labelNodeId(l.name), label: l.name }))}
              onAdd={addNode}
              onNew={startNew}
            />
          ) : null}
          {hint ? <p className="graph-note" role="status" data-testid="graph-hint">{t(hint)}</p> : null}
          {!hint && !writable && graph.nodes.length > 0 ? <p className="graph-note" role="status">{t("automations.graph.memberNote")}</p> : null}
        </div>
        {proposal ? <ProposalPanel onClose={() => void close()}>{renderProposal(proposal, shut)}</ProposalPanel>
          : open ? <GraphPanel key={open.id} slug={slug} automation={open} onClose={shut} onDirty={onDirty} />
          : drawn ? <GraphPanel key={`${drawn.from}>${drawn.to}`} slug={slug} automation={null} seed={drawn.seed} onClose={shut} onDirty={onDirty} />
          : creating ? <GraphPanel key="new" slug={slug} automation={null} onClose={shut} onDirty={onDirty} /> : null}
      </div>
    </div>
  );
}

/* The zoom buttons are Buttons in the kit's `graph-controls`; "Reset layout" (an admin) puts every node back to a computed place. */
function Controls({ onFit, onReset }: { onFit: () => void; onReset?: () => void }) {
  const { t } = useT();
  const { zoomIn, zoomOut } = useReactFlow();
  return (
    <div className="graph-controls">
      <Button iconOnly size="sm" aria-label={t("automations.graph.zoomIn")} icon={<Icon name="plus" size="sm" />} onClick={() => void zoomIn()} />
      <Button iconOnly size="sm" aria-label={t("automations.graph.zoomOut")} icon={<Icon name="dash" size="sm" />} onClick={() => void zoomOut()} />
      <Button iconOnly size="sm" aria-label={t("automations.graph.fit")} icon={<Icon name="maximize" size="sm" />} onClick={onFit} />
      {onReset ? <Button iconOnly size="sm" aria-label={t("automations.graph.reset")} title={t("automations.graph.reset")} icon={<Icon name="grip" size="sm" />} onClick={onReset} /> : null}
    </div>
  );
}

/* a node on the minimap: the kit's `graph-minimap-node`, coloured by the node's kind (its id says which) */
function MiniNode({ id, x, y, width, height }: { id: string; x: number; y: number; width: number; height: number }) {
  return <rect className="graph-minimap-node" data-kind={id.startsWith("w:") ? "who" : id.startsWith("l:") ? "label" : "moment"} x={x} y={y} width={width} height={height} />;
}
