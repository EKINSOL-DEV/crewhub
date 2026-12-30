/* CL-853 S3: mark a person restricted (an Intake requester: they reach only their own requests), or convert them back. The server
   previews first and writes nothing: what ends in each project, the work that stays on tickets, and the hash the confirmation carries.
   A `stale` answer (something changed since) shows the preview again. Every sentence about the person's access is the server's data
   or a fixed string; ticket titles are plain text. Primitives only: the card-dialog, Card, Button (the template import's pattern). */
import { useEffect, useId, useState } from "react";
import { accessStays, ApiError } from "../../api/client";
import type { RestrictionPreviewResponse, UserOut } from "../../api/types";
import { useConversionPreview, useConvert, useRestrict, useRestrictionPreview } from "../../api/users";
import { useT } from "../../i18n";
import { Button, Card, useCardDialog } from "../primitives";
import { useToast } from "../Toast";

export type RestrictionKind = "marking" | "conversion";
/** Converting back gives no role: what that means depends on where the roles stand. */
const WHAT = { unseeded: "restriction.what.conversion", seeded: "restriction.what.conversion.given", active: "restriction.what.conversion.on" };

export function RestrictionDialog({ user, kind, onClose }: { user: UserOut; kind: RestrictionKind; onClose: () => void }) {
  const { t } = useT();
  const titleId = useId();
  const dialog = useCardDialog({ onClose });
  const { toast } = useToast();
  const markPreview = useRestrictionPreview();
  const convertPreview = useConversionPreview();
  const restrict = useRestrict();
  const convert = useConvert();
  const preview = kind === "marking" ? markPreview : convertPreview;
  const confirm = kind === "marking" ? restrict : convert;
  const [response, setResponse] = useState<RestrictionPreviewResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Only describe or submit a preview for this person, operation and known account state.
  const matchingPreview = () => response && response.principalId === user.id && response.kind === kind && typeof response.disabled === "boolean" ? response : null;
  /* The server's code as one of the app's sentences (`error.<code>`), never its English message; only that somebody's access did not end is the server's own sentence. */
  const sentence = (e: unknown) => {
    const key = e instanceof ApiError && e.code !== "network" ? `error.${e.code}` : "";
    const known = key ? t(key) : "";
    return accessStays(e) ?? (known && known !== key ? known : t("restriction.err.other"));
  };
  const [checking, setChecking] = useState(true);
  const load = () => {
    setResponse(null);
    setChecking(true);
    preview.mutate(user.id, {
      onSuccess: setResponse,
      onError: (e) => setError(sentence(e)),
      onSettled: () => setChecking(false),
    });
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps -- one preview when the dialog opens
  useEffect(load, []);
  const go = () => {
    const current = matchingPreview();
    if (!current || confirm.isPending) return;
    setError(null);
    confirm.mutate(
      { id: current.principalId, hash: current.hash },
      {
        onSuccess: () => {
          toast(t(kind === "marking" ? "restriction.done.marking" : "restriction.done.conversion", { name: current.displayName }));
          onClose();
        },
        onError: (e) => {
          if (e instanceof ApiError && e.code === "stale") {
            setError(t("restriction.err.stale"));
            load();
          } else setError(sentence(e));
        },
      },
    );
  };
  const plan = matchingPreview();
  const message = response && !plan ? t("restriction.err.other") : error;
  const action = t(kind === "marking" ? "restriction.go.marking" : "restriction.go.conversion");
  const title = plan ? t(kind === "marking" ? "restriction.title.marking" : "restriction.title.conversion", { name: plan.displayName }) : action;
  const ending = (plan?.projects ?? []).filter((p) => p.ending.length > 0);
  const noFirstVersion = (plan?.projects ?? []).filter((p) => p.firstVersion === false);
  const out = plan?.outstanding;
  return (
    <dialog {...dialog} className="card-dialog" aria-labelledby={titleId} data-testid="restriction-dialog">
      <Card>
        <Card.Header title={title} titleId={titleId} />
        <Card.Body>
          <div className="stack">
            {plan === null ? (
              checking ? <p className="muted">{t("restriction.checking")}</p> : null
            ) : (
              <div className="stack" data-testid="restriction-plan">
                <p className="muted">{plan.disabled
                  ? t(kind === "marking" ? "restriction.disabled.marking" : "restriction.disabled.conversion")
                  : t(kind === "marking" ? "restriction.what.marking" : WHAT[plan.state])}</p>
                {plan.state === "unseeded" ? <p>{t(kind === "marking" ? "restriction.unseeded.marking" : "restriction.unseeded.conversion")}</p> : null}
                {ending.length > 0 ? (
                  <section>
                    <h3 className="help-group-title">{t("restriction.ending")}</h3>
                    <ul>{ending.map((p) => <li key={p.projectId}>{p.name}: {p.ending.map((e) => t(`accessRole.${e.role}`)).join(", ")}</li>)}</ul>
                  </section>
                ) : null}
                {kind === "conversion" ? <p>{t(plan.disabled ? "restriction.visible.disabled" : "restriction.visible", { count: plan.projects.length })}</p> : null}
                {noFirstVersion.length > 0 ? <p data-testid="restriction-no-first-version">{t("restriction.noFirstVersion", { projects: noFirstVersion.map((p) => p.name).join(", ") })}</p> : null}
                {out && out.assigned.count + out.waitingOn.count > 0 ? (
                  <section data-testid="restriction-outstanding">
                    <h3 className="help-group-title">{t("restriction.outstanding")}</h3>
                    <p className="muted">{t("restriction.outstanding.hint", { assigned: out.assigned.count, waiting: out.waitingOn.count })}</p>
                    <ul>{[...new Map([...out.assigned.tickets, ...out.waitingOn.tickets].map((ticket) => [ticket.key, ticket])).values()].map((ticket) => <li key={ticket.key}><span className="cell-mono">{ticket.key}</span> {ticket.title}</li>)}</ul>
                  </section>
                ) : null}
              </div>
            )}
            {message ? <p role="alert" data-testid="restriction-error">{message}</p> : null}
          </div>
        </Card.Body>
        <Card.Footer>
          <div className="cluster">
            <Button variant={kind === "marking" ? "danger" : "primary"} disabled={plan === null || confirm.isPending} onClick={go} data-testid="restriction-go">
              {action}
            </Button>
            <Button onClick={onClose}>{t("common.cancel")}</Button>
          </div>
        </Card.Footer>
      </Card>
    </dialog>
  );
}
