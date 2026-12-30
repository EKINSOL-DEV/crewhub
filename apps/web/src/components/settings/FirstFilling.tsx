/* The first filling of the project roles, above the comparison and only while they are not filled in: everything that stands in the way, who gets which role in which
   project, and one button with a dialog. The button is there only when nothing stands in the way; the server asks all of it again. Primitives only: Card (and its
   dialog), Chip, Field, Button. */
import { useId, useState } from "react";
import { ApiError } from "../../api/client";
import { useFillRoles } from "../../api/firstFilling";
import type { PermissionReport } from "../../api/permissionPreview";
import type { FillingObstacle, FirstFillingResponse, PermissionPreviewItem } from "../../api/types";
import { useT } from "../../i18n";
import { Button, Card, Chip, Field, useCardDialog } from "../primitives";

type T = ReturnType<typeof useT>["t"];

/** What stands in the way, in one line. */
function inTheWay(t: T, o: FillingObstacle, boundary: string): string {
  const projects = o.projects.join(", ");
  if (o.unreadable) return `${t(`firstFilling.unread.${o.kind}`, { projects })} ${t("firstFilling.unread")}`;
  if (o.kind !== "rights") return t(`firstFilling.way.${o.kind}`, { projects });
  return [
    t(o.changed === 1 ? "firstFilling.way.rightsOne" : "firstFilling.way.rights", { projects, changed: o.changed }),
    o.disabled ? t("firstFilling.way.disabled", { disabled: o.disabled }) : "",
    o.archived ? t("firstFilling.way.archived", { archived: o.archived }) : "",
    boundary === "on" ? "" : t("firstFilling.way.boundary", { switch: t("agents.features.boundary.label") }),
    t("firstFilling.way.see"),
  ].filter(Boolean).join(" ");
}

function WhoGetsWhat({ items }: { items: PermissionPreviewItem[] }) {
  const { t } = useT();
  const projects = new Map<string, PermissionPreviewItem[]>();
  for (const item of items) projects.set(item.project, [...(projects.get(item.project) ?? []), item]);
  return (
    <section className="stack">
      <h4 className="help-group-title">{t("firstVersion.gets")}</h4>
      {[...projects].map(([slug, rows]) => {
        const getting = rows.filter((row) => row.roles.length > 0);
        return (
          <div key={slug} className="table-wrap">
            <table className="table">
              <caption><bdi>{slug}</bdi>{rows[0]!.archived ? t("permissionPreview.archived") : ""}</caption>
              <thead><tr>
                <th scope="col">{t("firstFilling.account")}</th>
                <th scope="col">{t("firstFilling.roles")}</th>
                <th scope="col">{t("firstFilling.changes")}</th>
              </tr></thead>
              <tbody>
                {getting.length === 0 ? <tr><td colSpan={3}>{t("firstVersion.nobody")}</td></tr> : getting.map((row) => (
                  <tr key={row.principalId}>
                    <th scope="row"><bdi>{row.principalId}</bdi>{row.enabled ? null : <> <Chip tone="warn">{t("projectRoles.disabled")}</Chip></>}</th>
                    <td>{row.roles.map((role) => t(`accessRole.${role}`)).join(", ")}</td>
                    <td>{row.changes.length ? t(row.changes.length === 1 ? "firstFilling.changedOne" : "firstFilling.changed", { count: row.changes.length }) : t("firstFilling.same")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        );
      })}
      <p className="hint">{t("firstFilling.newOnes")}</p>
    </section>
  );
}

interface Asked { reason: string; onReason: (reason: string) => void; onDone: (done: FirstFillingResponse) => void; onChanged: () => void }

function FillDialog({ version, projects, reason, onReason, onDone, onChanged, onClose }: Asked & { version: string; projects: number; onClose: () => void }) {
  const { t } = useT();
  const titleId = useId();
  const fill = useFillRoles();
  const dialog = useCardDialog({ onClose, dismiss: !fill.isPending, initialFocus: "dialog" });
  const [refusal, setRefusal] = useState<string | null>(null);
  const why = reason.trim();
  const run = () => {
    if (!why || fill.isPending) return;
    setRefusal(null);
    fill.mutate({ reason: why, version }, {
      onSuccess: onDone,
      onError: (e) => {
        if (!(e instanceof ApiError)) return setRefusal(t("firstVersion.err.unsure"));
        const noCopy = (e.detail as { reason?: unknown } | null)?.reason === "no_copy";
        if (e.status === 409) onChanged();
        else setRefusal(noCopy || (e.status >= 400 && e.status < 500) ? e.message : t("firstVersion.err.unsure"));
      },
    });
  };
  return (
    <dialog {...dialog} tabIndex={-1} className="card-dialog" aria-labelledby={titleId} data-testid="first-filling-dialog">
      <Card>
        <Card.Header title={t("firstFilling.title")} titleId={titleId} />
        <Card.Body className="stack">
          {refusal ? <p role="alert">{refusal}</p> : null}
          <p>{t(projects === 1 ? "firstFilling.countOne" : "firstFilling.count", { count: projects })} {t("firstFilling.follows")}</p>
          <p>{t("firstFilling.notOn")}</p>
          <p><Chip tone="warn" className="chip-wrap">{t("firstFilling.noWayBack")}</Chip></p>
          <p>{t("firstFilling.copyFirst")}</p>
          <p>{t("firstFilling.byHand")}</p>
          <Field control="textarea" label={t("firstVersion.reason")} hint={t("firstFilling.reasonHint")} maxLength={200} rows={2} value={reason} onChange={(e) => onReason(e.currentTarget.value)} />
          {fill.isPending ? <p role="status">{t("firstFilling.busy")}</p> : null}
        </Card.Body>
        <Card.Footer className="cluster">
          <Button variant="primary" disabled={!why || fill.isPending} onClick={run}>{t("firstFilling.go")}</Button>
          <Button variant="ghost" disabled={fill.isPending} onClick={onClose}>{t("common.cancel")}</Button>
        </Card.Footer>
      </Card>
    </dialog>
  );
}

export function FirstFilling({ report, ...asked }: Asked & { report: PermissionReport }) {
  const { t } = useT();
  const [open, setOpen] = useState(false);
  const { fillingObstacles: way, items, version } = report;
  return (
    <section className="stack" data-testid="first-filling">
      <h3 className="help-group-title">{t("firstFilling.heading")}</h3>
      {way.length === 0 ? <p>{t("firstFilling.clear")}</p> : <>
        <p>{t("firstFilling.blocked")}</p>
        <ul>
          {way.flatMap((o) => (o.kind === "not_ready" ? o.sentences : [inTheWay(t, o, report.agentWriteBoundary)])).map((line) => <li key={line}>{line}</li>)}
        </ul>
      </>}
      {items.length > 0 && <WhoGetsWhat items={items} />}
      {way.length === 0 && <div className="cluster"><Button variant="primary" wrap onClick={() => setOpen(true)}>{t("firstFilling.open")}</Button></div>}
      {open && <FillDialog {...asked} version={version} projects={new Set(items.map((item) => item.project)).size} onClose={() => setOpen(false)} />}
    </section>
  );
}
