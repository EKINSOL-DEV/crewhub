/* The stored secrets that no running plugin reads (CL-939), in Settings > Plugins: only their names, each with Remove, which asks first. The server names them to an admin only, so nobody else has this card.
   It stays mounted with an empty list: the last row is gone before the answer of its removal is handled. Primitives only. */
import { useState } from "react";
import { ApiError } from "../api/client";
import { useRemoveKeptSecret } from "../api/plugins";
import { useT } from "../i18n";
import { AgentDialog } from "../components/agents/ActionDialog";
import { Button, Card, Chip } from "../components/primitives";
import { useToast } from "../components/Toast";
import type { PluginsResponse } from "./types";

type KeptSecret = NonNullable<PluginsResponse["keptSecrets"]>[number];

export function KeptSecrets({ secrets }: { secrets: readonly KeptSecret[] }) {
  const { t } = useT();
  const { toast } = useToast();
  const remove = useRemoveKeptSecret();
  const [asking, setAsking] = useState<KeptSecret | null>(null);
  const words = (s: KeptSecret) => ({ name: s.name, plugin: s.pluginId });
  const error = !remove.error ? undefined : remove.error instanceof ApiError ? remove.error.message : t("common.error");
  return (
    <>
      {secrets.length === 0 ? null : (
        <Card as="section" aria-labelledby="plugins-kept-title" data-testid="plugins-kept-secrets">
          <Card.Header title={t("plugins.kept.title")} titleId="plugins-kept-title" />
          <Card.Body className="stack">
            <p>{t("plugins.kept.intro")}</p>
            <ul className="plugin-secret-list" aria-labelledby="plugins-kept-title">
              {secrets.map((s) => {
                const id = `kept-${s.pluginId}-${s.name}`;
                return (
                  <li key={id} className="cluster" data-testid={id}>
                    <span id={id}>{t("plugins.kept.of", words(s))}</span>
                    <Chip>{t(s.running ? "plugins.kept.unused" : "plugins.kept.notRunning")}</Chip>
                    <Button id={`${id}-remove`} aria-labelledby={`${id}-remove ${id}`} variant="danger" size="sm" onClick={() => { remove.reset(); setAsking(s); }}>{t("plugins.secret.remove")}</Button>
                  </li>
                );
              })}
            </ul>
          </Card.Body>
        </Card>
      )}
      {asking ? (
        <AgentDialog title={t("plugins.kept.confirmTitle", words(asking))} onClose={() => setAsking(null)}>
          <p>{t("plugins.kept.confirm", words(asking))}</p>
          {error ? <p role="alert">{error}</p> : null}
          <div className="notice-actions">
            <Button variant="danger" disabled={remove.isPending} onClick={() => remove.mutate(asking, { onSuccess: () => { setAsking(null); toast(t("plugins.secret.removed", { name: asking.name })); } })}>{t("plugins.secret.remove")}</Button>
            <Button onClick={() => setAsking(null)}>{t("common.cancel")}</Button>
          </div>
        </AgentDialog>
      ) : null}
    </>
  );
}
