/* The Overview's Links block (CL-546), under Lead: the project's links (a label and where it goes), each opening in a new tab with
   rel="noopener noreferrer". A label is plain text: it is rendered as a text node, never as markup. The OWNER adds, edits and removes
   here (the server also demands the owner's session and Origin); the project's own lead does it with `crewhub project link`. Everyone else only
   reads, and a project with no links shows no block at all. An archived project's links are read only. Primitives only: Card, Button, Field. */
import { useState, type FormEvent } from "react";
import { useLinkMutations, useProjectLinks } from "../../api/projectLinks";
import type { ProjectLinkOut } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { useProjectsAuthed } from "../board/queries";
import { ConfirmRow, useConfirm } from "../settings/confirm";
import { Button, Card, Field } from "../primitives";
import { useToast } from "../Toast";

const LABEL_MAX = 60;
const URL_MAX = 2000;
const MAX_LINKS = 12;
const webUrl = (v: string) => /^https?:\/\/[^\s\\/?#@]+[^\s\\]*$/i.test(v.trim()); // the server reads the address the way a browser does: no backslash, space or login

function LinkForm({ initial, busy, onSave, onCancel }: { initial?: ProjectLinkOut; busy: boolean; onSave: (label: string, url: string) => void; onCancel: () => void }) {
  const { t } = useT();
  const [label, setLabel] = useState(initial?.label ?? "");
  const [url, setUrl] = useState(initial?.url ?? "");
  const labelBad = label.trim() === "" || label.trim().length > LABEL_MAX;
  const urlBad = !webUrl(url) || url.trim().length > URL_MAX;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!labelBad && !urlBad) onSave(label.trim(), url.trim());
  };
  return (
    <form className="overview-link-form" onSubmit={submit} data-testid="overview-link-form">
      <Field label={t("overview.links.label")} value={label} maxLength={LABEL_MAX} onChange={(e) => setLabel(e.target.value)} autoComplete="off" autoFocus />
      <Field label={t("overview.links.url")} hint={t("overview.links.urlHint")} value={url} maxLength={URL_MAX} inputMode="url" onChange={(e) => setUrl(e.target.value)} autoComplete="off" error={url !== "" && urlBad ? t("overview.links.urlBad") : undefined} />
      <div className="cluster overview-link-actions">
        <Button type="submit" variant="primary" size="sm" disabled={busy || labelBad || urlBad}>{t("common.save")}</Button>
        <Button type="button" size="sm" onClick={onCancel}>{t("common.cancel")}</Button>
      </div>
    </form>
  );
}

function LinkRow({ link, canEdit, slug }: { link: ProjectLinkOut; canEdit: boolean; slug: string }) {
  const { t } = useT();
  const { toastError } = useToast();
  const m = useLinkMutations(slug);
  const confirm = useConfirm();
  const [editing, setEditing] = useState(false);
  if (editing)
    return (
      <li data-link={link.id}>
        <LinkForm initial={link} busy={m.edit.isPending} onCancel={() => setEditing(false)} onSave={(label, url) => m.edit.mutate({ id: link.id, label, url }, { onSuccess: () => setEditing(false), onError: toastError })} />
      </li>
    );
  return (
    <li data-link={link.id}>
      <a className="overview-link" href={link.url} target="_blank" rel="noopener noreferrer">
        {link.label}
        <span className="sr-only"> {t("overview.links.opens")}</span>
      </a>
      <span className="muted overview-link-host">{link.host}</span>
      {canEdit ? (
        <span className="cluster overview-link-actions">
          {confirm.open ? (
            <ConfirmRow confirm={confirm} question={t("overview.links.removeAsk", { name: link.label })} disabled={m.remove.isPending} onConfirm={() => m.remove.mutate(link.id, { onError: toastError })} />
          ) : (
            <>
              <Button size="sm" aria-label={t("overview.links.editOf", { name: link.label })} onClick={() => setEditing(true)}>{t("overview.links.edit")}</Button>
              <Button size="sm" variant="danger" ref={confirm.trigger} aria-label={t("overview.links.removeOf", { name: link.label })} onClick={confirm.ask}>{t("overview.links.remove")}</Button>
            </>
          )}
        </span>
      ) : null}
    </li>
  );
}

export function ProjectLinks({ slug }: { slug: string }) {
  const { t } = useT();
  const { isOwner } = useSession();
  const { toastError } = useToast();
  const projects = useProjectsAuthed();
  const list = useProjectLinks(slug);
  const m = useLinkMutations(slug);
  const [adding, setAdding] = useState(false);
  const links = list.data?.links ?? [];
  const archived = projects.data?.projects.find((p) => p.slug === slug)?.archivedAt != null;
  const canEdit = isOwner && !archived;
  if (!canEdit && links.length === 0) return null; // nothing to show and nothing to add
  return (
    <section aria-labelledby="ov-links" data-testid="overview-links">
      <h2 className="overview-h" id="ov-links">
        {t("overview.links")}
      </h2>
      <Card>
        {links.length > 0 ? (
          <ul className="overview-links" aria-label={t("overview.links.list")}>
            {links.map((l) => (
              <LinkRow key={`${l.id}:${l.label}:${l.url}`} link={l} canEdit={canEdit} slug={slug} />
            ))}
          </ul>
        ) : (
          <Card.State>{t("overview.links.empty")}</Card.State>
        )}
        {canEdit ? (
          <Card.Footer>
            {adding ? (
              <LinkForm busy={m.add.isPending} onCancel={() => setAdding(false)} onSave={(label, url) => m.add.mutate({ label, url }, { onSuccess: () => setAdding(false), onError: toastError })} />
            ) : (
              <Button size="sm" disabled={links.length >= MAX_LINKS} onClick={() => setAdding(true)}>{links.length >= MAX_LINKS ? t("overview.links.full", { n: MAX_LINKS }) : t("overview.links.add")}</Button>
            )}
          </Card.Footer>
        ) : null}
      </Card>
    </section>
  );
}
