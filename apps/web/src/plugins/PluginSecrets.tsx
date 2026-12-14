/* The Secrets block of a plugin's card in Settings > Plugins (CL-259 step 3): one row per secret the plugin declares, with a Chip
   (Present, Missing, Cannot be read) and, for a human admin, a password Field (never pre-filled) with Save and, when there is one,
   Remove. A saved value is never shown again: the page cannot, because no route returns it. The typed value lives in this
   component's state only until the answer, and is cleared the moment the request goes out. Primitives only. */
import { useState } from "react";
import { ApiError } from "../api/client";
import { useT } from "../i18n";
import { Button, Chip, Field } from "../components/primitives";
import { useToast } from "../components/Toast";
import { useRemoveSecret, useSetSecret } from "../api/plugins";
import type { PluginOut, SecretOut, SecretsKeyState } from "./types";

function Row({ plugin, secret, admin, keyState }: { plugin: PluginOut; secret: SecretOut; admin: boolean; keyState: SecretsKeyState }) {
  const { t } = useT();
  const { toast } = useToast();
  const [value, setValue] = useState("");
  const save = useSetSecret(plugin.id, secret.name);
  const remove = useRemoveSecret(plugin.id, secret.name);
  const label = t("plugins.secret.label", { name: secret.name });
  const fail = (error: unknown) => toast(error instanceof ApiError ? error.message : t("plugins.secret.failed"));
  const noKey = keyState !== "ready";
  return (
    <li className="plugin-secret" data-testid={`plugin-secret-${plugin.id}-${secret.name}`} data-state={secret.state}>
      <span className="plugin-secret-name">
        <strong>{secret.name}</strong>
        <Chip>{t(`plugins.secret.state.${secret.state}`)}</Chip>
      </span>
      {secret.state === "unreadable" ? <p className="muted" role="status">{t("plugins.secret.unreadable")}</p> : null}
      {admin ? (
        <form
          className="cluster plugin-secret-form"
          onSubmit={(e) => {
            e.preventDefault();
            const typed = value;
            if (typed === "" || save.isPending) return;
            setValue(""); // gone from the page as soon as it is on its way
            save.mutate(typed, { onSuccess: () => toast(t("plugins.secret.saved", { name: secret.name })), onError: fail });
          }}
        >
          <Field
            type="password"
            label={label}
            hideLabel
            autoComplete="off"
            spellCheck={false}
            value={value}
            disabled={noKey}
            placeholder={t(secret.state === "present" ? "plugins.secret.replace" : "plugins.secret.new")}
            onChange={(e) => setValue(e.target.value)}
          />
          <Button type="submit" variant="primary" size="sm" disabled={noKey || value === "" || save.isPending}>{t("plugins.secret.save")}</Button>
          {secret.state !== "missing" ? (
            <Button variant="ghost" size="sm" disabled={remove.isPending} onClick={() => remove.mutate(undefined, { onSuccess: () => toast(t("plugins.secret.removed", { name: secret.name })), onError: fail })}>
              {t("plugins.secret.remove")}
            </Button>
          ) : null}
        </form>
      ) : null}
    </li>
  );
}

export function PluginSecrets({ plugin, admin, keyState }: { plugin: PluginOut; admin: boolean; keyState: SecretsKeyState }) {
  const { t } = useT();
  if (plugin.secrets.length === 0) return null;
  return (
    <section className="plugin-secrets" aria-labelledby={`plugin-${plugin.id}-secrets`} data-testid={`plugin-secrets-${plugin.id}`}>
      <h3 className="plugin-secrets-title" id={`plugin-${plugin.id}-secrets`}>{t("plugins.secrets.title")}</h3>
      {keyState !== "ready" ? (
        <p className="muted" role="status" data-testid="plugin-secrets-nokey">{t(keyState === "missing" ? "plugins.secrets.nokey" : "plugins.secrets.badkey")}</p>
      ) : null}
      <ul className="plugin-secret-list" aria-label={t("plugins.secrets.title")}>
        {plugin.secrets.map((s) => (
          <Row key={s.name} plugin={plugin} secret={s} admin={admin} keyState={keyState} />
        ))}
      </ul>
    </section>
  );
}
