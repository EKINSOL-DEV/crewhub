/* The owner gives one project the first version of its roles. The server previews: why the project has none, who gets which role, and per person who is left out
   what that person therefore cannot do and how it is given back. The confirmation carries the reason and the hash of what was shown; when something changed the
   dialog previews again. Primitives only: Card (and its dialog), Chip, Field, Button. */
import { useEffect, useId, useState } from "react";
import { ApiError } from "../../api/client";
import { useGiveFirstVersion, usePreviewFirstVersion } from "../../api/firstVersion";
import type { FirstVersionPreviewResponse } from "../../api/types";
import { useT } from "../../i18n";
import { Button, Card, Chip, Field, useCardDialog } from "../primitives";
import { formatMomentSentence } from "../../lib/time";
import { useToast } from "../Toast";

export function FirstVersionDialog({ slug, onClose, onGiven }: { slug: string; onClose: () => void; onGiven: () => void }) {
  const { t, lang } = useT();
  const { toast } = useToast();
  const titleId = useId();
  const preview = usePreviewFirstVersion(slug);
  const give = useGiveFirstVersion(slug);
  const dialog = useCardDialog({ onClose, dismiss: !give.isPending, initialFocus: "dialog" });
  const [plan, setPlan] = useState<FirstVersionPreviewResponse | null>(null);
  const [reason, setReason] = useState("");
  const [refusal, setRefusal] = useState<string | null>(null);
  const sentence = (e: unknown, lost: string) => (e instanceof ApiError && e.code === "stale" ? t("firstVersion.err.stale") : e instanceof ApiError && e.status >= 400 && e.status < 500 ? e.message : t(lost));
  const load = () => {
    setPlan(null);
    preview.mutate(undefined, { onSuccess: setPlan, onError: (e) => setRefusal(sentence(e, "firstVersion.err.preview")) });
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps -- one preview when the dialog opens
  useEffect(load, []);
  const why = reason.trim();
  const run = () => {
    if (!plan || !why || give.isPending) return;
    setRefusal(null);
    give.mutate({ reason: why, hash: plan.hash }, {
      onSuccess: () => {
        toast(t("firstVersion.done", { name: plan.name }));
        onGiven();
      },
      onError: (e) => {
        setRefusal(sentence(e, "firstVersion.err.unsure"));
        if (e instanceof ApiError && e.code === "stale") {
          dialog.ref.current?.focus(); /* the button that had the focus is off while it previews again */
          load();
        }
      },
    });
  };
  const label = (roles: string[]) => roles.map((role) => t(`accessRole.${role}`)).join(", ");
  const off = (disabled: boolean) => (disabled ? <> <Chip tone="warn">{t("projectRoles.disabled")}</Chip></> : null);
  return (
    <dialog {...dialog} tabIndex={-1} className="card-dialog" aria-labelledby={titleId} data-testid="first-version-dialog">
      <Card>
        <Card.Header title={t("firstVersion.title", { name: plan?.name ?? slug })} titleId={titleId} />
        <Card.Body className="stack">
          {refusal ? <p role="alert">{refusal}</p> : null}
          {preview.isPending ? <p className="muted" role="status">{t("projectRoles.checking")}</p> : null}
          {plan ? (
            <>
              <p><Chip tone="warn" className="chip-wrap">{plan.olderVersion}</Chip></p>
              <p>{t(plan.archived ? "firstVersion.madeArchived" : "firstVersion.made", { at: formatMomentSentence(t, plan.createdAt, { lang }) })}</p>
              <p>{t(plan.inForce === null ? "projectRoles.cannotRead" : plan.inForce ? "firstVersion.inForce" : "firstVersion.notYet")}</p>
              <section>
                <h3 className="help-group-title">{t("firstVersion.gets")}</h3>
                {plan.accounts.length > 0 ? <ul>{plan.accounts.map((a) => <li key={a.id}>{a.displayName}: {label(a.roles)}{off(a.disabled)}</li>)}</ul> : <p>{t("firstVersion.nobody")}</p>}
              </section>
              {plan.leftOut.length > 0 ? (
                <section data-testid="first-version-left-out">
                  <h3 className="help-group-title">{t("firstVersion.leftOut")}</h3>
                  <ul>
                    {plan.leftOut.map((a) => (
                      <li key={a.id}>
                        <p>{t(`firstVersion.${a.reason}`, { name: a.displayName, roles: label(a.roles) })}{off(a.disabled)}</p>
                        {a.cannot.length > 0 ? <><p>{t(a.cannot.some((x) => x.after === "conditional") ? "firstVersion.cannotSometimes" : "firstVersion.cannot", { name: a.displayName })}</p><ul>{a.cannot.map((x) => <li key={x.id}>{x.after === "conditional" ? t("projectRoles.sometimes", { what: x.name }) : x.name}{x.more ? <div className="hint">{x.summary}</div> : null}</li>)}</ul></> : null}
                        <p>{a.giveBack}</p>
                      </li>
                    ))}
                  </ul>
                </section>
              ) : null}
              {plan.restricted.length > 0 ? <p>{t("firstVersion.restricted", { names: plan.restricted.map((a) => a.displayName).join(", ") })}</p> : null}
              <Field control="textarea" label={t("firstVersion.reason")} hint={t("firstVersion.reasonHint")} maxLength={200} rows={2} value={reason} onChange={(e) => setReason(e.currentTarget.value)} />
            </>
          ) : null}
        </Card.Body>
        <Card.Footer className="cluster">
          <Button variant="primary" disabled={!plan || !why || give.isPending} onClick={run}>{t("firstVersion.go")}</Button>
          <Button variant="ghost" disabled={give.isPending} onClick={onClose}>{t("common.cancel")}</Button>
        </Card.Footer>
      </Card>
    </dialog>
  );
}
