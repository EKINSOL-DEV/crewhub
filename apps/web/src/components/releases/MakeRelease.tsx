/* "Make release" (CL-21): the form that turns the project's Done tickets into a draft release. It is an inline Card, used at
   the top of the Done column and on the Releases tab. Every done ticket is preselected (older ones too); the person can
   leave some out. The confirmed `{id, version}` list is the snapshot the server checks. */
import { useEffect, useId, useMemo, useRef, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError } from "../../api/client";
import { useT } from "../../i18n";
import { useProjectsAuthed } from "../board/queries";
import { Button, Card, Field } from "../primitives";
import { useToast } from "../Toast";
import { allReleases, releasePagePath, suggestVersion, utcDay } from "./format";
import { useCreateRelease, useReleasePreview, useReleases } from "../../api/releases";
import "./releases.css";

const PAGE = 20;

export function MakeRelease({ slug, onClose }: { slug: string; onClose: () => void }) {
  const { t } = useT();
  const navigate = useNavigate();
  const { toast, toastError } = useToast();
  const id = useId();
  const projects = useProjectsAuthed();
  const project = projects.data?.projects.find((p) => p.slug === slug);
  const scheme = project?.releaseScheme ?? null;
  const releases = useReleases(slug);
  const preview = useReleasePreview(slug);
  const create = useCreateRelease(slug);

  const titleField = useRef<HTMLInputElement>(null);
  useEffect(() => titleField.current?.focus(), []); // the form opens on its first field; the caller puts the focus back on close
  const [title, setTitle] = useState("");
  const [version, setVersion] = useState("");
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set()); // the ones the person unchecked
  const [shown, setShown] = useState(PAGE);
  const [error, setError] = useState<{ text: string; field?: "version" } | null>(null);

  const rows = preview.data?.tickets ?? [];
  const chosen = useMemo(() => rows.filter((r) => !left.has(r.id)), [rows, left]);
  const placeholder = suggestVersion(scheme, allReleases(releases.data).map((r) => r.version));

  /* A new preview (after a stale answer) drops choices for tickets that are gone. */
  useEffect(() => {
    setLeft((cur) => {
      const ids = new Set(rows.map((r) => r.id));
      const next = new Set([...cur].filter((x) => ids.has(x)));
      return next.size === cur.size ? cur : next;
    });
  }, [rows]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (chosen.length === 0 || create.isPending) return;
    setError(null);
    create.mutate(
      {
        tickets: chosen.map((r) => ({ id: r.id, version: r.version })),
        ...(title.trim() ? { title: title.trim() } : {}),
        ...(version.trim() ? { version: version.trim() } : {}),
      },
      {
        onSuccess: ({ release }) => {
          toast(t("releases.make.created", { number: release.number }), t("releases.make.createdText"));
          onClose();
          navigate(releasePagePath(slug, release.id));
        },
        onError: (err) => {
          if (!(err instanceof ApiError)) return toastError(err);
          if (err.code === "no_release_lead") setError({ text: t("releases.make.noLead") });
          else if (err.code === "snapshot_stale") {
            setError({ text: t("releases.make.stale") });
            void preview.refetch();
          } else if (err.code === "not_eligible") {
            setError({ text: t("releases.make.notEligible") });
            void preview.refetch();
          } else if (err.code === "exists") setError({ text: t("releases.make.versionTaken"), field: "version" });
          else if (err.code === "draft_exists") {
            const draft = (err.detail as { releaseId?: string } | null)?.releaseId;
            toast(t("releases.make.draftExists"));
            onClose();
            if (draft) navigate(releasePagePath(slug, draft));
          } else toastError(err);
        },
      },
    );
  };

  const older = new Set(rows.filter((r) => r.olderThanWindow).map((r) => r.id));
  return (
    <Card className="make-release" as="form" onSubmit={submit} aria-label={t("releases.make.title")} data-testid="make-release">
      <Card.Header title={t("releases.make.title")} titleId={`${id}-h`} headingLevel={2} />
      <Card.Body>
        <div className="make-release-fields">
          <Field ref={titleField} id={`${id}-title`} label={t("releases.make.titleLabel")} value={title} onChange={(e) => setTitle(e.target.value)} maxLength={120} placeholder={t("releases.make.titlePlaceholder", { date: utcDay() })} />
          {scheme ? (
            <Field
              id={`${id}-version`}
              label={t("releases.make.versionLabel")}
              value={version}
              onChange={(e) => setVersion(e.target.value)}
              maxLength={40}
              placeholder={placeholder ?? ""}
              hint={t("releases.make.versionHint")}
              error={error?.field === "version" ? error.text : undefined}
            />
          ) : null}
        </div>
        <fieldset className="make-release-list" aria-label={t("releases.make.list")}>
          {preview.isPending ? <p className="muted">{t("releases.make.loading")}</p> : null}
          {preview.isSuccess && rows.length === 0 ? <p className="muted">{t("releases.make.none")}</p> : null}
          <ul>
            {rows.slice(0, shown).map((r) => (
              <li key={r.id}>
                <Field
                  control="checkbox"
                  label={
                    <span className="make-release-ticket">
                      <span className="list-key">{r.key}</span> <span>{r.title}</span>
                      {older.has(r.id) ? <span className="muted"> · {t("releases.make.older")}</span> : null}
                    </span>
                  }
                  checked={!left.has(r.id)}
                  onChange={(e) =>
                    setLeft((cur) => {
                      const next = new Set(cur);
                      if (e.target.checked) next.delete(r.id);
                      else next.add(r.id);
                      return next;
                    })
                  }
                />
              </li>
            ))}
          </ul>
          {rows.length > shown ? (
            <Button size="sm" onClick={() => setShown((n) => n + PAGE)}>
              {t("releases.make.more", { n: rows.length - shown })}
            </Button>
          ) : null}
        </fieldset>
        {rows.length > 0 ? (
          <p className="muted" aria-live="polite">
            {t("releases.make.selected", { n: chosen.length, total: rows.length })}
          </p>
        ) : null}
        {error && !error.field ? (
          <p className="release-error" role="alert">
            {error.text}
          </p>
        ) : null}
      </Card.Body>
      <Card.Footer>
        <Button type="submit" variant="primary" disabled={chosen.length === 0 || create.isPending}>
          {t("releases.make.submit")}
        </Button>
        <Button type="button" onClick={onClose}>
          {t("releases.make.cancel")}
        </Button>
      </Card.Footer>
    </Card>
  );
}
