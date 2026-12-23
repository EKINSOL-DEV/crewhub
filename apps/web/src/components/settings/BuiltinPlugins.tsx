/* CL-859: the built-in plugins an admin can remove from this installation, and restore (Settings → Features). A removal says who, when and why. What the feature sends and writes stops at once; the plugin itself
   goes or comes back at the next start of the server, and the row says so. A project's own switch is not touched. Made of primitives only. */
import { useState } from "react";
import { ApiError } from "../../api/client";
import { usePlugins, useSetBuiltinRemoved } from "../../api/plugins";
import { usePrincipals } from "../../api/principals";
import type { PluginsResponse } from "../../api/types";
import { useT } from "../../i18n";
import { formatDay } from "../../lib/time";
import { AgentDialog } from "../agents/ActionDialog";
import { Button, Card, Chip, Field } from "../primitives";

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
  const send = (body: { removed: boolean; reason: string; revision: number }) => change.mutate({ id: plugin.id, ...body }, { onSettled: () => setAsking(null) });
  return (
    <div className="stack" data-testid={`builtin-${plugin.id}`}>
      <div className="cluster">
        <span>{name}</span>
        <Chip.Dot tone={STATE[plugin.state]}>{t(`settings.builtin.state.${plugin.state}`)}</Chip.Dot>
        {removed && plugin.pending !== "restore" ? (
          <Button disabled={change.isPending} onClick={() => send({ removed: false, reason: "", revision: plugin.revision })}>{t("settings.builtin.restore")}</Button>
        ) : (
          <Button variant="danger" disabled={change.isPending} onClick={() => { change.reset(); setReason(""); setAsking(plugin); }}>{t("settings.builtin.remove")}</Button>
        )}
      </div>
      {removed && plugin.removedAt ? <p className="hint">{t("settings.builtin.removedBy", { who, date: formatDay(plugin.removedAt), reason: plugin.reason })}</p> : null}
      {plugin.pending ? <p className="hint">{t(`settings.builtin.pending.${plugin.pending}`)}</p> : null}
      {error ? <p role="alert">{error}</p> : null}
      {asking ? (
        <AgentDialog title={t("settings.builtin.confirmTitle", { name })} onClose={() => setAsking(null)}>
          <p>{t(`settings.builtin.confirm.${plugin.id}`)}</p>
          <Field label={t("settings.builtin.reason")} value={reason} maxLength={300} onChange={(e) => setReason(e.target.value)} />
          <div className="notice-actions">
            <Button variant="danger" disabled={!reason.trim() || change.isPending} onClick={() => send({ removed: true, reason: reason.trim(), revision: asking.revision })}>{t("settings.builtin.remove")}</Button>
            <Button onClick={() => setAsking(null)}>{t("common.cancel")}</Button>
          </div>
        </AgentDialog>
      ) : null}
    </div>
  );
}

export function BuiltinPlugins() {
  const { t } = useT();
  const list = (usePlugins().data?.builtins ?? []).filter((b) => b.removable);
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
