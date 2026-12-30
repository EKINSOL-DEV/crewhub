/* CL-377 S4: import a project types FILE. Choose the file, the server checks it and says what is new, already the same, a clash and left out (nothing is written yet),
   the person chooses for EVERY clash (nothing preselected; "Keep mine for every clash" is a shortcut), then Import does it in one step and says what happened.
   The file's own text (labels) is plain text; every sentence about a problem is the server's. Primitives only: the card-dialog, Card, Field, Button. */
import { useId, useState } from "react";
import { ApiError, failureKey } from "../../../api/client";
import type { ImportChoice, ImportItemOut, ImportPlanOut, ImportResultOut } from "../../../api/types";
import { useT } from "../../../i18n";
import { Button, Card, Field, useCardDialog } from "../../primitives";
import { useImportApply, useImportPreview } from "../../../api/projectTypes";

export const MAX_IMPORT_BYTES = 1_000_000;
const itemKey = (i: ImportItemOut) => `${i.kind}:${i.key}`;
/* Literal keys (no template), so the i18n key check sees each one. */
const ERR: Record<string, string> = {
  not_a_crewhub_file: "types.import.err.not_a_crewhub_file",
  file_too_new: "types.import.err.file_too_new",
  file_damaged: "types.import.err.file_damaged",
  payload_too_large: "types.import.err.payload_too_large",
  stale: "types.import.err.stale",
  too_many_attempts: "types.import.err.too_many_attempts",
  notJson: "types.import.err.notJson",
};
const CHOICE: Record<ImportChoice, string> = { keep: "types.import.choice.keep", replace: "types.import.choice.replace", copy: "types.import.choice.copy" };
const KIND: Record<ImportItemOut["kind"], string> = { template: "types.import.kind.template", type: "types.import.kind.type" };

/** Every clash has a choice: the only thing that enables Import. */
export const allChosen = (plan: ImportPlanOut, choices: Record<string, ImportChoice>) => plan.items.filter((i) => i.status === "clash").every((i) => choices[itemKey(i)] !== undefined);

export function ImportDialog({ onClose }: { onClose: () => void }) {
  const { t } = useT();
  const titleId = useId();
  const preview = useImportPreview();
  const apply = useImportApply();
  const [file, setFile] = useState<{ name: string; data: unknown } | null>(null);
  const [plan, setPlan] = useState<ImportPlanOut | null>(null);
  const [result, setResult] = useState<ImportResultOut | null>(null);
  const [choices, setChoices] = useState<Record<string, ImportChoice>>({});
  const [error, setError] = useState<string | null>(null);
  const dialog = useCardDialog({ onClose });
  const codeOf = (e: unknown) => (e instanceof ApiError ? e.code : "");
  const fail = (e: unknown) => setError(ERR[codeOf(e)] ?? failureKey(e, "types.import.err.other"));

  const pick = async (picked: File | undefined) => {
    setError(null);
    setFile(null);
    if (!picked) return;
    if (picked.size > MAX_IMPORT_BYTES) return setError("types.import.err.payload_too_large");
    try {
      setFile({ name: picked.name, data: JSON.parse(await picked.text()) as unknown });
    } catch {
      setError("types.import.err.notJson");
    }
  };
  const check = () => {
    if (!file) return;
    setError(null);
    preview.mutate(file.data, { onSuccess: (p) => { setPlan(p); setChoices({}); }, onError: fail });
  };
  const go = () => {
    if (!file || !plan || !allChosen(plan, choices)) return;
    setError(null);
    apply.mutate({ file: file.data as never, fileName: file.name, choices, planDigest: plan.planDigest }, { onSuccess: setResult, onError: (e) => { fail(e); if (codeOf(e) === "stale") setPlan(null); } });
  };

  const items = plan?.items ?? [];
  const group = (status: ImportItemOut["status"]) => items.filter((i) => i.status === status);
  const clashes = group("clash");
  const leftOut = items.flatMap((i) => (i.leftOut ?? []).map((x) => ({ item: i, what: x })));
  const word = (x: string) => x.split(":").slice(1).join(":");
  const done = result !== null;
  const list = (xs: string[] | undefined) => (xs ?? []).map((x) => x.replace(/^(template|type):/, "")).join(", ");

  return (
    <dialog {...dialog} className="card-dialog" aria-labelledby={titleId} data-testid="import-dialog">
      <Card>
        <Card.Header title={t("types.import.title")} titleId={titleId} />
        <Card.Body>
          <div className="stack">
            {done ? (
              <div data-testid="import-done">
                <p><strong>{t("types.import.done.title")}</strong></p>
                <ul>
                  {(result.added ?? []).length > 0 ? <li>{t("types.import.done.added", { list: list(result.added) })}</li> : null}
                  {(result.replaced ?? []).length > 0 ? <li>{t("types.import.done.replaced", { list: list(result.replaced) })}</li> : null}
                  {(result.copied ?? []).length > 0 ? <li>{t("types.import.done.copied", { list: list(result.copied) })}</li> : null}
                  {(result.kept ?? []).length > 0 ? <li>{t("types.import.done.kept", { list: list(result.kept) })}</li> : null}
                  {(result.leftOut ?? []).length > 0 ? <li>{t("types.import.done.left", { list: (result.leftOut ?? []).join(", ") })}</li> : null}
                </ul>
                {[result.added, result.replaced, result.copied].every((x) => (x ?? []).length === 0) ? <p className="muted">{t("types.import.done.none")}</p> : null}
              </div>
            ) : plan === null ? (
              <>
                <p className="muted">{t("types.import.pick")}</p>
                <Field control="file" id="import-file" label={t("types.import.file")} accept="application/json,.json" onChange={(e) => void pick(e.target.files?.[0])} data-testid="import-file" />
              </>
            ) : (
              <div className="stack" data-testid="import-plan">
                {items.length === 0 ? <p className="muted">{t("types.import.nothing")}</p> : null}
                {(["new", "same"] as const).map((status) => group(status).length > 0 ? (
                  <section key={status} data-testid={`import-${status}`}>
                    <h3 className="help-group-title">{t(status === "new" ? "types.import.group.new" : "types.import.group.same")}</h3>
                    <ul>{group(status).map((i) => <li key={itemKey(i)}>{t(KIND[i.kind])}: {i.label}</li>)}</ul>
                  </section>
                ) : null)}
                {clashes.length > 0 ? (
                  <section className="stack" data-testid="import-clashes">
                    <h3 className="help-group-title">{t("types.import.group.clash")}</h3>
                    <div><Button size="sm" onClick={() => setChoices(Object.fromEntries(clashes.filter((i) => i.choices?.includes("keep")).map((i) => [itemKey(i), "keep" as const])))} data-testid="import-keep-all">{t("types.import.keepAll")}</Button></div>
                    {clashes.map((i) => (
                      <div key={itemKey(i)} data-testid="import-clash">
                        <Field control="select" id={`import-${itemKey(i)}`} label={t("types.import.clashFor", { kind: t(KIND[i.kind]), name: i.label })} value={choices[itemKey(i)] ?? ""}
                          onChange={(e) => { const next = { ...choices }; if (e.target.value === "") delete next[itemKey(i)]; else next[itemKey(i)] = e.target.value as ImportChoice; setChoices(next); }}
                          hint={i.reason === "builtin" ? t("types.import.reason.builtin") : i.reason === "archived" ? t("types.import.reason.archived") : undefined}>
                          <option value="">{t("types.import.choose")}</option>
                          {(i.choices ?? []).map((c) => <option key={c} value={c}>{t(CHOICE[c])}</option>)}
                        </Field>
                      </div>
                    ))}
                  </section>
                ) : null}
                {leftOut.length > 0 || group("invalid").length > 0 ? (
                  <section data-testid="import-left">
                    <h3 className="help-group-title">{t("types.import.group.left")}</h3>
                    <ul>
                      {group("invalid").map((i) => <li key={itemKey(i)}>{t("types.import.invalid", { kind: t(KIND[i.kind]), name: i.label, problem: i.problem ?? "" })}</li>)}
                      {leftOut.map(({ item, what }) => <li key={`${itemKey(item)}-${what}`}>{what.startsWith("skill:") ? t("types.import.leftOut.skill", { name: word(what) }) : t("types.import.leftOut.assignment", { name: item.label })}</li>)}
                    </ul>
                  </section>
                ) : null}
              </div>
            )}
            {error ? <p role="alert" data-testid="import-error">{t(error)}</p> : null}
          </div>
        </Card.Body>
        <Card.Footer>
          <div className="cluster">
          {done ? (
            <Button variant="primary" onClick={onClose}>{t("types.import.close")}</Button>
          ) : plan === null ? (
            <>
              <Button variant="primary" disabled={!file || preview.isPending} onClick={check} data-testid="import-check">{preview.isPending ? t("types.import.checking") : t("types.import.check")}</Button>
              <Button onClick={onClose}>{t("common.cancel")}</Button>
            </>
          ) : (
            <>
              <Button variant="primary" disabled={!allChosen(plan, choices) || apply.isPending || items.every((i) => i.status === "invalid")} onClick={go} data-testid="import-go">{apply.isPending ? t("types.import.importing") : t("types.import.go")}</Button>
              <Button onClick={() => { setPlan(null); setFile(null); setError(null); }}>{t("types.import.back")}</Button>
              <Button onClick={onClose}>{t("common.cancel")}</Button>
            </>
          )}
          </div>
        </Card.Footer>
      </Card>
    </dialog>
  );
}
