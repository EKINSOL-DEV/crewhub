/* The toolbar across the top of the Automations graph (CL-519): quick-add for the boxes an automation is drawn between. The editor Toolbar as a bar (the kit's `toolbar-graph`, its `toolbar-btn`s and thin separators), one tooltip per button
   (`data-tip`), the moment, agent and label buttons open a Menu. A choice only puts a box on the graph (kept, saved with the layout); an automation is saved only through the builder's Save. */
import { STATUSES } from "../../../api/types";
import { useT } from "../../../i18n";
import { Icon } from "../../Icon";
import { Button, Menu, type MenuItem } from "../../primitives";

export interface ToolbarChoice { id: string; label: string }

export function GraphToolbar({ agents, labels, onAdd, onNew }: {
  agents: ToolbarChoice[];
  labels: ToolbarChoice[];
  /** put the box with this node id on the graph */
  onAdd: (nodeId: string) => void;
  onNew: () => void;
}) {
  const { t } = useT();
  const tip = (key: string) => t(`automations.graph.toolbar.${key}`);
  const moment = (id: string, label: string, icon: "plus" | "user" | "inbox" | "clock" | "send"): MenuItem => ({ label, icon: <Icon name={icon} size="sm" />, onSelect: () => onAdd(`m:${id}`) });
  const moments: MenuItem[] = [
    moment("created", tip("created"), "plus"),
    moment("assigned", tip("assigned"), "user"),
    { group: tip("moves") },
    ...STATUSES.map((s): MenuItem => ({ label: s === "backlog" ? t("status.backlog") : t(`automations.moment.${s}`), icon: <Icon name={`st-${s === "in_progress" ? "progress" : s}`} size="sm" />, onSelect: () => onAdd(`m:${s}`) })),
    { separator: true },
    moment("archived", tip("archived"), "inbox"),
    moment("quiet", tip("quiet"), "clock"),
    moment("release", tip("release"), "send"),
  ];
  const agentItems: MenuItem[] = agents.length ? agents.map((a) => ({ label: a.label, icon: <Icon name="bot" size="sm" />, onSelect: () => onAdd(a.id) })) : [{ label: tip("agentNone"), disabled: true }];
  const labelItems: MenuItem[] = labels.length ? labels.map((l) => ({ label: l.label, icon: <Icon name="tag" size="sm" />, onSelect: () => onAdd(l.id) })) : [{ label: tip("labelNone"), disabled: true }];
  return (
    <div className="toolbar toolbar-graph" role="group" aria-label={t("automations.graph.toolbar")} data-testid="graph-toolbar">
      <Menu trigger={{ label: null, variant: "toolbar", iconOnly: true, ariaLabel: tip("moment"), icon: <Icon name="clock" />, caret: true, className: "toolbar-btn-menu", data: { tip: tip("moment") } }} items={moments} name={tip("momentMenu")} />
      <span className="toolbar-sep" aria-hidden="true" />
      <Button variant="toolbar" iconOnly aria-label={tip("lead")} data-tip={tip("lead")} data-testid="graph-add-lead" icon={<Icon name="users" />} onClick={() => onAdd("w:lead")} />
      <Menu trigger={{ label: null, variant: "toolbar", iconOnly: true, ariaLabel: tip("agent"), icon: <Icon name="spark" />, caret: true, className: "toolbar-btn-menu", data: { tip: tip("agent") } }} items={agentItems} name={tip("agentMenu")} />
      <span className="toolbar-sep" aria-hidden="true" />
      <Menu trigger={{ label: null, variant: "toolbar", iconOnly: true, ariaLabel: tip("label"), icon: <Icon name="tag" />, caret: true, className: "toolbar-btn-menu", data: { tip: tip("label") } }} items={labelItems} name={tip("labelMenu")} />
      <Button variant="toolbar" iconOnly aria-label={tip("checklist")} data-tip={tip("checklist")} data-testid="graph-add-checklist" icon={<Icon name="checklist" />} onClick={() => onAdd("l:_checklist")} />
      <div className="toolbar-end">
        <Button variant="primary" size="sm" icon={<Icon name="plus" size="sm" />} onClick={onNew} data-testid="graph-new">{t("automations.graph.new")}</Button>
      </div>
    </div>
  );
}
