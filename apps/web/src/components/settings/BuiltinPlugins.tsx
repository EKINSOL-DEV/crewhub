/* CL-859: the built-in plugins an admin can remove from this installation, and restore (Settings → Features). A removal says who, when and why. What the feature sends and writes stops at once; the plugin itself
   goes or comes back at the next start of the server, and the row says so. A project's own switch is not touched. Made of primitives only. */
import { useState } from "react";
import { ApiError, faultOf } from "../../api/client";
import { usePlugins, useSetBuiltinRemoved, useTryBuiltinAgain } from "../../api/plugins";
import { usePrincipals } from "../../api/principals";
import type { PluginsResponse } from "../../api/types";
import { useT } from "../../i18n";
import { formatDay } from "../../lib/time";
import { AgentDialog } from "../agents/ActionDialog";
import { Button, Card, Chip, Field } from "../primitives";
import { useToast } from "../Toast";

type Builtin = PluginsResponse["builtins"][number];
const STATE = { ok: "done", removed: "idle", unavailable: "maybe", left_out: "maybe" } as const;

function Row({ plugin }: { plugin: Builtin }) {
  const { t } = useT();
  const people = usePrincipals().data?.principals ?? [];
  const change = useSetBuiltinRemoved();
  const [asking, setAsking] = useState<Builtin | null>(null); // the row as it was when the dialog opened: its revision goes back with the answer
  const [reason, setReason] = useState("");
  const name = t(`settings.builtin.${plugin.id}`);
  const removed = plugin.state === "removed";
  const who = people.find((p) => p.id === plugin.removedBy)?.displayName ?? plugin.removedBy;
  const error = !change.error ? undefined : change.error instanceof ApiError ? change.error.message : t("common.error");
  const send = (body: { removed: boolean; reason: string; revision: number }) => change.mutate({ id: plugin.id, ...body }, { onSuccess: () => setAsking(null), onError: (e) => { if (!faultOf(e)) setAsking(null); } }); // after a fault the dialog stays, with the reason
  return (
    <div className="stack" data-testid={`builtin-${plugin.id}`}>
      <div className="cluster">
        <span>{name}</span>
        <Chip.Dot tone={STATE[plugin.state]}>{t(`settings.builtin.state.${plugin.state}`)}</Chip.Dot>
        {removed && plugin.pending !== "restore" ? (
          <Button disabled={change.isPending} onClick={() => send({ removed: false, reason: "", revision: plugin.revision })}>{t("settings.builtin.restore")}</Button>
        ) : !plugin.removable ? null : (
          <Button variant="danger" disabled={change.isPending} onClick={() => { change.reset(); setReason(""); setAsking(plugin); }}>{t("settings.builtin.remove")}</Button>
        )}
      </div>
      {removed && plugin.removedAt ? <p className="hint">{t("settings.builtin.removedBy", { who, date: formatDay(plugin.removedAt), reason: plugin.reason })}</p> : null}
      {plugin.waits ? <Card variant="notice" state="attention" role="alert"><Card.Body><p className="notice-text">{t(`settings.builtin.waits.${plugin.id}`)}</p></Card.Body></Card> : null}
      {plugin.pending ? <p className="hint">{t(`settings.builtin.pending.${plugin.pending}`)}</p> : null}
      {error && !asking ? <p role="alert">{error}</p> : null}
      {asking ? (
        <AgentDialog title={t("settings.builtin.confirmTitle", { name })} onClose={() => setAsking(null)}>
          <p>{t(`settings.builtin.confirm.${plugin.id}`)}</p>
          <Field label={t("settings.builtin.reason")} value={reason} maxLength={300} onChange={(e) => setReason(e.target.value)} />
          {error ? <p role="alert">{error}</p> : null}
          <div className="notice-actions">
            <Button variant="danger" disabled={!reason.trim() || change.isPending} onClick={() => send({ removed: true, reason: reason.trim(), revision: asking.revision })}>{t("settings.builtin.remove")}</Button>
            <Button onClick={() => setAsking(null)}>{t("common.cancel")}</Button>
          </div>
        </AgentDialog>
      ) : null}
    </div>
  );
}

/** What the last start made of handing Deploy, Releases and Milestones to their packages: since when, in red why not, or which of them cannot be asked now. Nothing while the server decides itself. */
export function HandOver() {
  const { t } = useT();
  const done = usePlugins().data?.handOver;
  if (!done) return null;
  const names = (ids: string[]) => ids.map((id) => t(`settings.handOver.${id}`)).join(", ");
  const byServer = done.notReady.filter((id) => !done.paused.includes(id));
  return (
    <Card as="section" aria-labelledby="settings-hand-over-title" data-testid="settings-hand-over">
      <Card.Header title={t("settings.handOver.title")} titleId="settings-hand-over-title" />
      <Card.Body className="stack">
        {!done.since ? <p role="alert" className="hint-error">{t("settings.handOver.failed", { names: names(done.notReady) })}</p>
          : done.notReady.length === 0 ? <p>{t("settings.handOver.since", { date: formatDay(done.since) })}</p>
          : <>
              {done.paused.length > 0 ? <p role="alert" className="hint-error">{t("settings.handOver.paused", { names: names(done.paused) })}</p> : null}
              {byServer.length > 0 ? <p>{t("settings.handOver.byServer", { names: names(byServer) })}</p> : null}
            </>}
      </Card.Body>
    </Card>
  );
}

/** Who really decides for each built-in feature now, as the server says it and not as the setting was written: a setting that did not arrive shows here. */
export function WhoDecides() {
  const { t } = useT();
  const list = usePlugins().data?.decides;
  const { toast, toastError } = useToast();
  const again = useTryBuiltinAgain();
  if (!list) return null;
  const retry = (id: string) =>
    again.mutate(id, {
      onSuccess: () => toast(t("settings.decides.retried", { name: t(`settings.decides.${id}`) })),
      onError: toastError,
    });
  return (
    <Card as="section" aria-labelledby="settings-who-decides-title" data-testid="settings-who-decides">
      <Card.Header title={t("settings.decides.title")} titleId="settings-who-decides-title" />
      <Card.Body className="stack">
        <p className="subtle">{t("settings.decides.intro")}</p>
        {list.map((one) => (
          <div key={one.id} className="cluster">
            <span id={`decides-${one.id}`}>{t(`settings.decides.${one.id}`)}: {t(`settings.decides.by.${one.by}`)}</span>
            {one.by === "too_late" || one.by === "slow" ? <Button id={`retry-${one.id}`} aria-labelledby={`retry-${one.id} decides-${one.id}`} disabled={again.isPending} onClick={() => retry(one.id)}>{t("settings.decides.retry")}</Button> : null}
          </div>
        ))}
      </Card.Body>
    </Card>
  );
}

export function BuiltinPlugins() {
  const { t } = useT();
  const list = (usePlugins().data?.builtins ?? []).filter((b) => b.removable || b.waits);
  if (list.length === 0) return null;
  return (
    <Card as="section" aria-labelledby="settings-builtin-title" data-testid="settings-builtin-plugins">
      <Card.Header title={t("settings.builtin.title")} titleId="settings-builtin-title" />
      <Card.Body className="stack">
        <p className="subtle">{t("settings.builtin.intro")}</p>
        {list.map((b) => <Row key={b.id} plugin={b} />)}
      </Card.Body>
    </Card>
  );
}
