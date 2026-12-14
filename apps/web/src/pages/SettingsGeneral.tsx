/* /settings/general (CL-582): what this crewhub calls itself: a subtitle under "crewhub" and the colour of the circle next to it. Everybody
   on the installation sees both (side menu, sign-in page); only the owner changes them (the server checks it too). The subtitle is text,
   rendered as text everywhere. The colour is any colour (a Field of type "color"); "Default colour" empties it, and the stylesheet then
   shows the default. No colour is written in this file: the picker starts from the page's accent colour, read from the page. */
import { useState, type FormEvent } from "react";
import { useInstanceBrand, useSetInstanceBrand } from "../api/instance";
import AdminOnly from "../components/settings/AdminOnly";
import { Button, Card, Field } from "../components/primitives";
import { useToast } from "../components/Toast";
import { useT } from "../i18n";
import { useSession } from "../state/session";

/** The page's own accent colour as #rrggbb, where the picker starts while nothing is chosen (a canvas turns any CSS colour into that form). */
function shownColour(): string {
  try {
    const probe = document.createElement("span");
    probe.style.color = "var(--accent)";
    document.body.append(probe);
    const resolved = getComputedStyle(probe).color;
    probe.remove();
    const ctx = document.createElement("canvas").getContext("2d");
    if (!ctx) return "";
    ctx.fillStyle = resolved;
    return /^#[0-9a-f]{6}$/.test(ctx.fillStyle) ? ctx.fillStyle : "";
  } catch {
    return "";
  }
}

export default function SettingsGeneralPage() {
  const { t } = useT();
  const { isOwner } = useSession();
  const { toast, toastError } = useToast();
  const brand = useInstanceBrand().data;
  const save = useSetInstanceBrand();
  const [draft, setDraft] = useState<{ subtitle?: string; colour?: string }>({}); // what the person typed; else what is stored
  const [shown] = useState(shownColour);
  const subtitle = draft.subtitle ?? brand?.subtitle ?? "";
  const colour = draft.colour ?? brand?.markColour ?? "";
  const setSubtitle = (value: string) => setDraft((d) => ({ ...d, subtitle: value }));
  const setColour = (value: string) => setDraft((d) => ({ ...d, colour: value }));
  function submit(e: FormEvent) {
    e.preventDefault();
    save.mutate({ subtitle: subtitle.trim(), markColour: colour }, { onSuccess: () => { setDraft({}); toast(t("common.saved")); }, onError: toastError });
  }
  return (
    <AdminOnly>
      <section className="narrow" data-testid="settings-general">
        <Card as="form" onSubmit={submit}>
          <Card.Header title={t("settings.general.title")} />
          <Card.Body className="stack">
            <p className="hint">{t("settings.general.intro")}</p>
            <Field
              label={t("settings.general.subtitle")}
              id="brand-subtitle"
              maxLength={24}
              value={subtitle}
              onChange={(e) => setSubtitle(e.target.value)}
              hint={t("settings.general.subtitleHint")}
              disabled={!isOwner}
            />
            <div className="brand-colour-row">
              <Field
                label={t("settings.general.colour")}
                id="brand-colour"
                type="color"
                controlClassName="input-colour"
                value={colour || shown}
                onChange={(e) => setColour(e.target.value)}
                disabled={!isOwner}
              />
              {isOwner ? <Button size="sm" type="button" onClick={() => setColour("")} disabled={colour === ""} data-testid="brand-default-colour">{t("settings.general.defaultColour")}</Button> : null}
            </div>
            {isOwner ? (
              <div><Button variant="primary" size="sm" type="submit" disabled={save.isPending}>{t("common.save")}</Button></div>
            ) : (
              <p className="hint" data-testid="brand-owner-only">{t("settings.general.ownerOnly")}</p>
            )}
          </Card.Body>
        </Card>
      </section>
    </AdminOnly>
  );
}
