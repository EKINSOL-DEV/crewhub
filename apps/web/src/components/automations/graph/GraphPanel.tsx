/* The side panel of the Automations graph (CL-496 S2): a Card on the canvas's right that hosts the EXISTING builder form for the arrow's automation. Nothing saves except through the builder's
   own Save (and Delete, with its question); the panel adds no write path. A lead's proposal (state proposed) shows what the list shows for it, supplied by the page. */
import { useEffect, useState, type ReactNode } from "react";
import type { AutomationOut } from "../../../api/types";
import { useToast } from "../../Toast";
import { Button, Card, Chip } from "../../primitives";
import { Icon } from "../../Icon";
import { useT } from "../../../i18n";
import { AutomationForm } from "../builder/AutomationForm";
import type { Draft } from "../builder/draft";
import { useBuilder } from "../builder/useBuilder";
import { useDeleteAutomation } from "../../../api/automations";
import { isConflict } from "../../../api/errors";
import "../builder/builder.css";

interface Props {
  slug: string;
  /** the automation the arrow belongs to; null is a new one (a blank draft, nothing saved until Save) */
  automation: AutomationOut | null;
  /** a new automation starts from this draft (an arrow drawn between two nodes) */
  seed?: Draft;
  onClose: () => void;
  onDirty: (dirty: boolean) => void;
}

export function GraphPanel({ slug, automation, seed, onClose, onDirty }: Props) {
  const b = useBuilder({ slug, id: automation?.id ?? "", onSaved: onClose }, seed);
  const { t, readOnly, dirty, canSave, save, complete, draft } = b;
  const { toast, toastError } = useToast();
  const del = useDeleteAutomation(slug);
  const [asking, setAsking] = useState(false);
  useEffect(() => { onDirty(dirty); return () => onDirty(false); }, [dirty, onDirty]);
  const state = automation ? t(`automations.state.${automation.state === "on" || automation.state === "off" ? automation.state : "draft"}`) : null;
  const remove = automation === null ? undefined : () => del.mutate({ id: automation.id, version: automation.version }, {
    onSuccess: () => { toast(t("automations.deleted")); onClose(); },
    onError: (e) => (isConflict(e) ? b.reload() : toastError(e)),
    onSettled: () => setAsking(false),
  });
  return (
    <Card as="aside" variant="graph-panel" aria-label={t("automations.graph.panel")}>
      <Card.Header title={<>{draft.name || automation?.name || b.title}{state ? <Chip>{state}</Chip> : null}</>} action={<Button iconOnly variant="ghost" size="sm" aria-label={t("automations.graph.panel.close")} icon={<Icon name="x" size="sm" />} onClick={onClose} />} />
      <Card.Body><AutomationForm b={b} /></Card.Body>
      {readOnly ? null : (
        <Card.Footer>
          {automation === null ? (
            <Button variant="ghost" size="sm" onClick={onClose}>{t("automations.builder.cancel")}</Button>
          ) : asking ? (
            <div role="group" aria-label={t("automations.delete.ask", { name: automation.name })}>
              <Button variant="danger" size="sm" disabled={del.isPending} onClick={remove}>{t("automations.delete.confirm")}</Button>
              <Button size="sm" onClick={() => setAsking(false)}>{t("automations.delete.cancel")}</Button>
            </div>
          ) : (
            <Button variant="danger" size="sm" onClick={() => setAsking(true)}>{t("automations.delete")}</Button>
          )}
          {!complete ? <span className="subtle">{t("automations.builder.hint.empty")}</span> : null}
          <Button variant="primary" onClick={save} disabled={!canSave}>{t(automation === null ? "automations.builder.save" : "automations.builder.saveChanges")}</Button>
        </Card.Footer>
      )}
    </Card>
  );
}

/** What the panel shows for a lead's proposal: the page's own card with its Open and Decline. */
export function ProposalPanel({ children, onClose }: { children: ReactNode; onClose: () => void }) {
  const { t } = useT();
  return (
    <Card as="aside" variant="graph-panel" aria-label={t("automations.graph.panel")}>
      <Card.Header title={t("automations.proposals.title")} action={<Button iconOnly variant="ghost" size="sm" aria-label={t("automations.graph.panel.close")} icon={<Icon name="x" size="sm" />} onClick={onClose} />} />
      <Card.Body>{children}</Card.Body>
    </Card>
  );
}
