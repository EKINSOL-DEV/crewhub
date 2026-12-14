/* Project page, Labels card (CL-26 T45): the project's own labels, each renamed, recoloured or deleted here (delete is off while a
   ticket carries the label, and says how many), plus a create row. The global labels follow, read-only, with a scope chip.
   Every save is a compare-and-swap on the label's revision (409 reloads the list). The colours are the palette's five. */
import { useState, type FormEvent } from "react";
import type { LabelColor, LabelOut } from "../../../api/types";
import { ApiError } from "../../../api/client";
import { useT } from "../../../i18n";
import { MissingHint, labelChecks } from "../../MissingHint";
import { Button, Card, Chip, Field } from "../../primitives";
import { useToast } from "../../Toast";
import { ChoiceMenu } from "./ChoiceMenu";
import { COLORS } from "./General";
import { isConflict } from "../../../api/errors";
import { useGlobalLabels, useLabelMutations, useProjectLabels } from "../../../api/labels";

type Mutations = ReturnType<typeof useLabelMutations>;

function useLabelToasts() {
  const { t } = useT();
  const { toast, toastError } = useToast();
  return (e: unknown) => {
    if (isConflict(e)) toast(t("project.labels.conflictTitle"), t("project.labels.conflictText"));
    else if (e instanceof ApiError && e.code === "exists") toast(t("common.error"), t("project.labels.exists"));
    else toastError(e);
  };
}

const colorChoices = (t: ReturnType<typeof useT>["t"]) => COLORS.map((c) => ({ value: c, label: t(`projects.color.${c}`) }));

/* Remounted when the label changes on the server (the `key` at the call site), so it starts from what the server holds. */
function LabelRow({ label, m, readOnly }: { label: LabelOut; m: Mutations; readOnly: boolean }) {
  const { t } = useT();
  const { toast } = useToast();
  const fail = useLabelToasts();
  const [name, setName] = useState(label.name);
  const used = label.usage ?? 0;
  const inUse = used === 0 ? null : used === 1 ? t("project.labels.inUse.one") : t("project.labels.inUse.other", { n: used });
  const dirty = name.trim() !== label.name;
  const busy = m.patch.isPending || m.remove.isPending;
  const save = (e: FormEvent) => {
    e.preventDefault();
    if (!dirty || name.trim() === "" || busy || readOnly) return;
    m.patch.mutate({ id: label.id, revision: label.revision, name: name.trim() }, {
      onSuccess: () => toast(t("project.labels.renamed", { name: name.trim() })),
      onError: fail,
    });
  };
  const recolour = (v: string | null) => {
    if (v === null || busy) return;
    m.patch.mutate({ id: label.id, revision: label.revision, color: v as LabelColor }, { onError: fail });
  };
  const remove = () =>
    m.remove.mutate({ id: label.id, revision: label.revision }, {
      onSuccess: () => toast(t("project.labels.deleted", { name: label.name })),
      onError: fail,
    });
  return (
    <tr data-label={label.name} data-label-id={label.id}>
      <td data-label={t("project.labels.col.label")}>
        <form className="cluster label-edit" onSubmit={save} aria-label={t("project.labels.edit", { name: label.name })}>
          <Chip.Label tone={label.color}>{label.name}</Chip.Label>
          <Field label={t("project.labels.name")} hideLabel size="sm" maxLength={40} value={name} disabled={readOnly} onChange={(e) => setName(e.target.value)} />
          <Button type="submit" size="sm" disabled={readOnly || !dirty || name.trim() === "" || busy}>{t("common.save")}</Button>
        </form>
      </td>
      <td data-label={t("project.labels.col.colour")}>
        <ChoiceMenu label={t("project.labels.colour")} value={label.color} disabled={readOnly || busy} onChange={recolour} choices={colorChoices(t)} />
      </td>
      <td className="cell-mono" data-label={t("project.labels.col.used")}>{used}</td>
      <td>
        <Button variant="danger" size="sm" disabled={readOnly || busy || used > 0} onClick={remove} title={inUse || undefined}>
          {t("project.labels.delete")}
        </Button>
        {inUse ? <span className="sr-only">{inUse}</span> : null}
      </td>
    </tr>
  );
}

function CreateRow({ m, readOnly }: { m: Mutations; readOnly: boolean }) {
  const { t } = useT();
  const { toast } = useToast();
  const fail = useLabelToasts();
  const [name, setName] = useState("");
  const [color, setColor] = useState<LabelColor>("mist");
  const blocked = readOnly || name.trim() === "" || m.create.isPending;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (blocked) return;
    m.create.mutate({ name: name.trim(), color }, {
      onSuccess: () => {
        toast(t("project.labels.created", { name: name.trim() }));
        setName("");
      },
      onError: fail,
    });
  };
  return (
    <Card.Body as="form" className="label-create" onSubmit={submit} aria-label={t("project.labels.new")} data-testid="label-create">
      <Field label={t("project.labels.newName")} id="label-new-name" className="field-grow" maxLength={40} value={name} disabled={readOnly} onChange={(e) => setName(e.target.value)} />
      <ChoiceMenu label={t("project.labels.colour")} value={color} disabled={readOnly} onChange={(v) => v !== null && setColor(v as LabelColor)} choices={colorChoices(t)} />
      <Button variant="primary" type="submit" disabled={blocked}>{t("project.labels.add")}</Button>
      <MissingHint checks={labelChecks(name, readOnly)} />
    </Card.Body>
  );
}

export function LabelsCard({ slug, readOnly }: { slug: string; readOnly: boolean }) {
  const { t } = useT();
  const q = useProjectLabels(slug);
  const globals = useGlobalLabels();
  const m = useLabelMutations(slug);
  const own = q.data?.labels.filter((l) => l.projectId !== null) ?? [];
  return (
    <Card as="section" aria-labelledby="labels-title" data-testid="project-labels">
      <Card.Header title={t("project.labels")} titleId="labels-title" />
      <Card.State>{t("project.labels.help")}</Card.State>
      {q.isPending ? <Card.State role="status">{t("common.loading")}</Card.State> : null}
      {q.isError ? <Card.State role="alert">{t("project.labels.loadError")}</Card.State> : null}
      {q.data ? (
        <>
          {own.length === 0 ? (
            <Card.State data-testid="labels-empty">{t("project.labels.empty")}</Card.State>
          ) : (
            <div className="table-wrap">
              <table className="table table-stack labels-table" aria-labelledby="labels-title">
                <thead>
                  <tr>
                    <th>{t("project.labels.col.label")}</th>
                    <th>{t("project.labels.col.colour")}</th>
                    <th>{t("project.labels.col.used")}</th>
                    <th><span className="sr-only">{t("project.labels.col.actions")}</span></th>
                  </tr>
                </thead>
                <tbody>
                  {own.map((l) => <LabelRow key={`${l.id}:${l.revision}`} label={l} m={m} readOnly={readOnly} />)}
                </tbody>
              </table>
            </div>
          )}
          <CreateRow m={m} readOnly={readOnly} />
        </>
      ) : null}
      <Card.Body data-testid="labels-global">
        <h3 id="labels-global-title">{t("project.labels.global")}</h3>
        <p className="project-route">{t("project.labels.globalHelp")}</p>
        {globals.isError ? <Card.State role="alert">{t("project.labels.loadError")}</Card.State> : null}
        <ul className="label-global" aria-labelledby="labels-global-title">
          {(globals.data?.labels ?? []).map((l) => (
            <li key={l.id} data-label-id={l.id}>
              <Chip.Label tone={l.color}>{l.name}</Chip.Label>
              <Chip>{t("project.labels.scopeGlobal")}</Chip>
            </li>
          ))}
        </ul>
      </Card.Body>
    </Card>
  );
}
