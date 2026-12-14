/* The side panel of the ticket page (CL-113, design B): the properties card first (CL-610.11): priority, kind, assignee, waiting on, labels, then the latest activity, the
   blockers and links and the plugin cards (CL-523: the actions are in the second row under the project bar, TicketActions). Each value is a chip menu (Menu's chip trigger);
   labels are chips with an "Edit labels" button under them. Every edit sends the `version` the page
   loaded; a 409 refetches the ticket and shows a "reload" hint toast (the control snaps back to the server value). */
import { useState, type ReactNode } from "react";
import { useProjects } from "../../api/projects";
import { useShortcutHandler } from "../../state/shortcutHandlers";
import { useSession } from "../../state/session";
import { Link } from "react-router-dom";
import type { Kind, Priority, Ticket } from "../../api/types";
import { KINDS, PRIORITIES } from "../../api/types";
import { useT } from "../../i18n";
import { Avatar } from "../Avatar";
import { Icon, type IconName } from "../Icon";
import { ProjectMark } from "../ProjectMark";
import { useProjectLabels } from "../../api/labels";
import { usePrincipals } from "../../api/principals";
import { Button, Card, Chip as ChipUi, Field, kitPriority } from "../primitives";
import { StatusMenu, actionTarget } from "./TicketActions";
import { availableActions, useTicketActions, useTicketBusy } from "./actions";
import { MilestoneProp } from "./MilestoneProp";
import { PanelFold } from "./panelFold";
import { PropMenu, type PropMenuItem } from "./PropMenu";
import { releaseShort } from "../board/release";
import { releasePagePath } from "../releases/format";
import { ReadyButton } from "../deploy/ReadyButton";
import { useTicketEdits } from "./ticketEdits";
import { Time } from "../Time";

const NONE = "";

/* `s` and `a` (CL-15) press the property chips: the menu opens exactly as by a click. */
const pressChip = (testid: string) => () => document.querySelector<HTMLButtonElement>(`[data-testid="${testid}"]`)?.click();
const pressStatus = pressChip("prop-status"); /* module-level: stable identities, registered once */
const pressAssignee = pressChip("prop-assignee");

/* Slots of the panel, below the properties: the latest activity and the blockers and links (the page wires their data), and the
   page's own "reply" (focus the composer). */
export interface PanelSlots {
  latest?: ReactNode;
  connections?: ReactNode;
  plugins?: ReactNode; // CL-521: the plugin cards that sit in the side column
  onReply?: () => void; // the desktop page's actions row holds it now (CL-523)
  /** CL-151: told once when this panel moved a Review ticket to Done. */
  onClosing?: () => Promise<void>;
  onClosed?: () => void;
  onPark?: () => void; // the desktop page's actions row holds it now (CL-523)
}

/* `compact` (the phone's Details tab): the properties card alone, with the status as its first row, not sticky. */
export function PropertyPanel({ ticketRef, ticket, latest, connections, plugins, onClosing, onClosed, compact = false }: { ticketRef: string; ticket: Ticket; compact?: boolean } & PanelSlots) {
  const { t } = useT();
  useShortcutHandler("status", pressStatus);
  useShortcutHandler("assignee", pressAssignee);
  const projects = useProjects();
  const edits = useTicketEdits(ticketRef, ticket);
  const principals = usePrincipals();
  const labels = useProjectLabels(ticket.project.slug, 60_000);
  const [editingLabels, setEditingLabels] = useState(false);
  const actions = useTicketActions();
  const flying = useTicketBusy(ticket.id);
  const busy = edits.busy || flying;
  /* An archived ticket keeps its status, assignee and waiting-on: anything that would wake a lane is refused (409). */
  const archived = !!ticket.archivedAt;
  const release = ticket.release ?? null; /* older mocks omit the field */
  const { principal } = useSession();
  const target = actionTarget(ticket);
  const lead = projects.data?.projects.find((p) => p.slug === ticket.project.slug)?.lead ?? null;
  const quick = archived ? { ...availableActions(target, principal?.id, lead), assignToMe: false, assignToLead: false, waitOnMe: false } : availableActions(target, principal?.id, lead);
  const people = (principals.data?.principals ?? []).filter((p) => p.kind !== "system");

  const personItems = (current: string | null): PropMenuItem[] => [
    { value: NONE, text: t("ticket.prop.none"), checked: current === null },
    ...people.map((p) => ({
      value: p.id,
      text: p.displayName,
      checked: current === p.id,
      icon: <Avatar kind={p.kind} name={p.displayName} size="xs" />,
    })),
  ];
  const personTrigger = (p: Ticket["assignee"]) =>
    p ? (
      <>
        <Avatar kind={p.kind} name={p.displayName} size="xs" />
        <span>{p.displayName}</span>
      </>
    ) : (
      <span className="muted">{t("ticket.prop.none")}</span>
    );

  const projectLabels = labels.data?.labels ?? [];
  const chosen = new Set(ticket.labels.map((l) => l.id));
  const project = projects.data?.projects.find((p) => p.slug === ticket.project.slug);
  const projectName = project?.name ?? ticket.project.key;
  const toggleLabel = (id: string) => {
    if (busy) return;
    const next = new Set(chosen);
    if (!next.delete(id)) next.add(id);
    edits.patch({ labels: [...next] });
  };

  return (
    <aside className="ticket-aside" data-compact={compact ? "" : undefined} id="props" aria-label={t("ticket.props")}>
      <PropsFold compact={compact}>
      <Card as="section">
        {compact ? null : <Card.Header title={t("ticket.props")} />}
        <Card.Body>
          <dl className="meta-list">
            {compact ? (
              <>
                <dt>{t("ticket.prop.status")}</dt>
                <dd><StatusMenu ticketRef={ticketRef} ticket={ticket} onClosing={onClosing} onClosed={onClosed} /><ReadyButton ticket={ticket} disabled={busy || archived} /></dd>
              </>
            ) : null}
            <dt>{t("ticket.prop.priority")}</dt>
            <dd>
              <PropMenu
                label={t("ticket.prop.setPriority")}
                current={t(`priority.${ticket.priority}`)}
                tone="priority"
                triggerData={{ priority: kitPriority(ticket.priority), testid: "prop-priority" }}
                disabled={busy}
                onSelect={(v) => edits.patch({ priority: v as Priority })}
                trigger={
                  <>
                    <Icon name={`pr-${kitPriority(ticket.priority)}` as IconName} />
                    <span>{t(`priority.${ticket.priority}`)}</span>
                  </>
                }
                items={PRIORITIES.map((p) => ({
                  value: p,
                  text: t(`priority.${p}`),
                  checked: ticket.priority === p,
                  icon: <Icon name={`pr-${kitPriority(p)}` as IconName} />,
                }))}
              />
            </dd>
            <dt>{t("ticket.prop.kind")}</dt>
            <dd>
              <PropMenu
                label={t("ticket.prop.setKind")}
                current={t(`kind.${ticket.kind}`)}
                triggerData={{ testid: "prop-kind" }}
                disabled={busy}
                onSelect={(v) => edits.patch({ kind: v as Kind })}
                trigger={<span>{t(`kind.${ticket.kind}`)}</span>}
                items={KINDS.map((k) => ({ value: k, text: t(`kind.${k}`), checked: ticket.kind === k }))}
              />
            </dd>
            <dt>{t("ticket.prop.assignee")}</dt>
            <dd>
              <PropMenu
                label={t("ticket.prop.setAssignee")}
                current={ticket.assignee?.displayName ?? t("ticket.prop.none")}
                triggerData={{ testid: "prop-assignee" }}
                disabled={busy || archived}
                onSelect={(v) => edits.patch({ assigneeId: v === NONE ? null : v })}
                trigger={personTrigger(ticket.assignee)}
                items={personItems(ticket.assignee?.id ?? null)}
              />
              {quick.assignToMe || quick.assignToLead ? (
                <div className="quick-actions">
                  {quick.assignToMe ? (
                    <Button size="sm" wrap variant="ghost" disabled={busy} data-testid="assign-me" onClick={() => void actions.assignToMe(target)}>
                      {t("actions.assignToMe")}
                    </Button>
                  ) : null}
                  {quick.assignToLead && lead ? (
                    <Button size="sm" wrap variant="ghost" disabled={busy} data-testid="assign-lead" onClick={() => void actions.assignToLead(target)}>
                      {t("actions.assignToLead", { lead: lead.displayName })}
                    </Button>
                  ) : null}
                </div>
              ) : null}
            </dd>
            <dt>{t("ticket.prop.waitingOn")}</dt>
            <dd>
              <PropMenu
                label={t("ticket.prop.setWaitingOn")}
                current={ticket.waitingOn?.displayName ?? t("ticket.prop.none")}
                triggerData={{ testid: "prop-waiting" }}
                disabled={busy || archived}
                onSelect={(v) => edits.patch({ waitingOnId: v === NONE ? null : v })}
                trigger={personTrigger(ticket.waitingOn)}
                items={personItems(ticket.waitingOn?.id ?? null)}
              />
              {quick.waitOnMe ? (
                <div className="quick-actions">
                  <Button size="sm" wrap variant="ghost" disabled={busy} data-testid="wait-me" onClick={() => void actions.waitOnMe(target)}>
                    {t("actions.waitOnMe")}
                  </Button>
                </div>
              ) : null}
            </dd>
            <dt>{t("ticket.prop.labels")}</dt>
            <dd>
              <div className="chip-row label-values">
                {ticket.labels.length === 0 ? <span className="muted">{t("ticket.prop.noLabels")}</span> : null}
                {ticket.labels.map((l) => (
                  <ChipUi.Label key={l.id} tone={l.color}>{l.name}</ChipUi.Label>
                ))}
              </div>
              <Button size="sm" expanded={editingLabels} onClick={() => setEditingLabels((v) => !v)}>
                {t(editingLabels ? "ticket.prop.doneLabels" : "ticket.prop.editLabels")}
              </Button>
              {editingLabels ? (
                <fieldset className="label-picker" aria-disabled={busy || undefined}>
                  <legend className="sr-only">{t("ticket.prop.labels")}</legend>
                  {labels.isSuccess && projectLabels.length === 0 ? <span className="muted text-sm">{t("ticket.prop.noLabelsDefined")}</span> : null}
                  {projectLabels.map((l) => (
                    <Field key={l.id} control="checkbox" label={<ChipUi.Label tone={l.color}>{l.name}</ChipUi.Label>} checked={chosen.has(l.id)} onChange={() => toggleLabel(l.id)} />
                  ))}
                </fieldset>
              ) : null}
            </dd>
            <MilestoneProp ticketRef={ticketRef} ticket={ticket} edits={edits} disabled={archived} />
            {release ? (
              <>
                <dt>{t("archive.prop.release")}</dt>
                <dd>
                  <ChipUi.Link
                    type="release"
                    to={releasePagePath(ticket.project.slug, release.id)}
                    linkKey={release.state === "draft" ? t("archive.prop.releaseDraft", { number: release.number }) : t("archive.prop.releaseIn", { name: releaseShort(t, release) })}
                  />
                </dd>
              </>
            ) : null}
            <dt>{t("ticket.prop.project")}</dt>
            <dd>
              <Link className="actor" to={`/p/${ticket.project.slug}`} style={{ textDecoration: "none" }}>
                <ProjectMark project={{ key: ticket.project.key, color: project?.color ?? null, icon: project?.icon ?? null, imageUrl: project?.imageUrl ?? null, name: project?.name }} />
                <span className="actor-name">{projectName}</span>
              </Link>
            </dd>
            <dt>{t("ticket.prop.created")}</dt>
            <dd className="muted tnum"><Time iso={ticket.createdAt} kind="moment" /></dd>
          </dl>
        </Card.Body>
      </Card>
      </PropsFold>
      <SideCards compact={compact} latest={latest} connections={connections} plugins={plugins} />
    </aside>
  );
}

/* CL-610.11: the cards BELOW the properties in the desktop's side column: the latest activity, the blockers and links, the plugin cards. The properties (priority, kind, assignee,
   waiting on, labels) are the facts a person changes most, so they come first; the sticky column is only as tall as the window, and these used to push them out of sight. The
   phone's compact Details card has none of them. Each keeps its own fold (`ticket.latest`, `ticket.connections`). */
function SideCards({ compact, latest, connections, plugins }: Readonly<{ compact: boolean } & Pick<PanelSlots, "latest" | "connections" | "plugins">>) {
  const { t } = useT();
  return compact ? null : (
    <>
      <PanelFold panel="ticket.latest">{latest}</PanelFold>
      <PanelFold panel="ticket.connections">
        <Card as="section">
          <Card.Header title={t("ticket.connections.label")} />
          <Card.Body>{connections}</Card.Body>
        </Card>
      </PanelFold>
      {plugins}
    </>
  );
}

/* CL-525: the properties card folds on the desktop's side column; the phone's Details card (`compact`) stays as it is. */
function PropsFold({ compact, children }: { compact: boolean | undefined; children: ReactNode }) {
  return compact ? <>{children}</> : <PanelFold panel="ticket.props">{children}</PanelFold>;
}
