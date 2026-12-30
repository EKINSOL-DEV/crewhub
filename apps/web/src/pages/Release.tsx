/* /p/:slug/releases/:id (CL-21): one release. Header, checklist, notes (a person edits them), details, the tickets of the
   snapshot and the actions. "Ask to publish" is a request: the project lead finishes the notes, tags and publishes; the
   person can withdraw it. Deleting a draft puts its tickets back in Done. */
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ApiError } from "../api/client";
import { isConflict } from "../api/errors";
import type { Release, ReleaseTicket } from "../api/types";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { Crumbs } from "../components/Crumbs";
import { FeatureOff } from "../components/board/FeatureOff";
import { Notice } from "../components/Notice";
import { useProjectPageCrumbs } from "../components/projectCrumbs";
import { Icon } from "../components/Icon";
import { Button, Card, Chip, Field } from "../components/primitives";
import { releaseName, releasesPath, shortSha } from "../components/releases/format";
import {
  useDeleteRelease, usePatchRelease, useRelease, useReleasesFeature, useRequestPublish, useWithdrawPublishRequest, useWriteReleaseReport,
} from "../api/releases";
import { ReleaseStateChip } from "../components/releases/StateChip";
import RichTextEditor from "../components/richtext/RichTextEditor";
import { useDescriptionEdit } from "../components/richtext/useDescriptionEdit";
import { ConfirmRow, useConfirm } from "../components/settings/confirm";
import { useToast } from "../components/Toast";
import { RichView } from "../components/ticket/Rich";
import { ProjectPrRepo } from "../components/ticket/TicketKeyLink";
import { byText, byTicketKey, byTime, byNumber, sortRows, useTableSort, type Compare } from "../components/table/sort";
import { SortTh } from "../components/table/SortTh";
import { STATUSES } from "../api/types";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { ReleaseTicketsPhone } from "../mobile/ReleaseTickets";
import { ProjectBarOnly } from "../mobile/ProjectBarOnly";
import { useSession } from "../state/session";
import "../components/board/board.css";
import "../components/releases/releases.css";
import { formatAgo, formatDay } from "../lib/time";
import { Time } from "../components/Time";


function Checklist({ release }: { release: Release }) {
  const { t } = useT();
  return (
    <Card>
      <Card.Header title={t("release.checklist")} headingLevel={2} />
      <Card.Body>
        <ul className="checklist" data-testid="release-checklist">
          {release.checklist.map((c) => {
            const requested = c.step === "publish" && c.state === "pending" ? release.publishRequest : null;
            return (
              <li key={c.step} data-step={c.step} data-state={c.state}>
                <Icon name={c.state === "done" ? "st-done" : "st-backlog"} />
                <span>{t(`release.step.${c.step}`)}</span>
                <span className="check-state muted text-sm">
                  {requested
                    ? t("release.step.publishRequested", { name: requested.by.displayName })
                    : c.step === "tag" && c.state === "done" && release.githubTagUrl
                      ? null
                      : t(`release.step.${c.state}`)}
                </span>
                {c.step === "tag" && c.state === "done" && release.githubTagUrl ? (
                  <Chip.Link type="github" href={release.githubTagUrl} target="_blank" rel="noopener noreferrer nofollow" linkKey={t("release.step.tagged", { sha: shortSha(release.tagSha) })} />
                ) : null}
              </li>
            );
          })}
        </ul>
      </Card.Body>
    </Card>
  );
}

export function Notes({ release, slug }: { release: Release; slug: string }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const patch = usePatchRelease(slug, release.id);
  const rel = useRelease(release.id);
  const canEdit = !release.deletedAt;
  const { editing, setEditing, draft, setDraft, problem, conflict, setConflict, setStartRevision, empty, changed, start, save } = useDescriptionEdit({
    saved: release.body,
    revision: release.revision,
    words: { saved: t("release.notes.saved"), tooLong: t("release.notes.tooLong"), noAttachments: t("release.notes.noAttachments") },
    send: (body, revision, handlers) => patch.mutate({ revision, body }, handlers),
  });
  /* "Reload" keeps what the person typed (as a milestone's description does): the editor stays open, and the next save carries the revision the page has NOW (the refetch is awaited,
     so a save pressed at once cannot send the old one). */
  const reload = async () => {
    const fresh = await rel.refetch();
    setStartRevision(fresh.data?.release.revision ?? release.revision);
    setConflict(false);
  };
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(release.bodyMarkdown ?? "");
      toast(t("release.notes.copied"), t("release.notes.copyText"));
    } catch (e) {
      toastError(e);
    }
  };
  return (
    <Card>
      <Card.Header
        title={t("release.notes")}
        headingLevel={2}
        action={
          canEdit && !editing ? (
            <Button size="sm" onClick={start}>
              {t("release.notes.edit")}
            </Button>
          ) : undefined
        }
      />
      <Card.Body>
        {editing ? (
          <div data-testid="notes-editor">
            <RichTextEditor profile="ticket" value={draft} onChange={setDraft} placeholder={t("release.notes.placeholder")} attachments={false} />
            {conflict ? (
              <div className="cluster release-conflict release-error" role="alert" data-testid="notes-conflict">
                <span>{t("release.notes.conflict")}</span>
                <Button size="sm" onClick={() => void reload()}>
                  {t("release.notes.reload")}
                </Button>
              </div>
            ) : null}
            {problem ? (
              <p className="release-error" role="alert" data-testid="notes-problem">
                {problem}
              </p>
            ) : null}
            <div className="release-notes-actions">
              <Button variant="primary" disabled={patch.isPending || conflict || !changed} onClick={save}>
                {t("release.notes.save")}
              </Button>
              <Button onClick={() => setEditing(false)}>{t("release.notes.cancel")}</Button>
            </div>
          </div>
        ) : empty ? (
          <p className="muted">{t("release.notes.empty")}</p>
        ) : (
          <div data-testid="release-notes">
            <ProjectPrRepo slug={slug}>
              <RichView body={release.body} className="prose release-notes-view" />
            </ProjectPrRepo>
            <div className="release-notes-actions">
              <Button size="sm" onClick={() => void copy()}>
                {t("release.notes.copy")}
              </Button>
            </div>
          </div>
        )}
      </Card.Body>
    </Card>
  );
}

function Details({ release, slug }: { release: Release; slug: string }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const patch = usePatchRelease(slug, release.id);
  const rel = useRelease(release.id);
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState(release.title);
  const [version, setVersion] = useState(release.version ?? "");
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [startRevision, setStartRevision] = useState(release.revision); // as in Notes: the edit's own starting point
  const versioned = release.versioning !== null || release.version !== null;
  const locked = release.frozen;
  useEffect(() => {
    if (!open) {
      setTitle(release.title);
      setVersion(release.version ?? "");
    }
  }, [open, release.title, release.version]);
  if (release.deletedAt) return null;
  const save = () => {
    setError(null);
    const body: { revision: number; title?: string; version?: string | null } = { revision: startRevision };
    if (title.trim() && title.trim() !== release.title) body.title = title.trim();
    if (versioned && !locked && (version.trim() || null) !== release.version) body.version = version.trim() || null;
    if (body.title === undefined && body.version === undefined) return setOpen(false);
    patch.mutate(body, {
      onSuccess: () => {
        setOpen(false);
        toast(t("release.details.saved"));
      },
      onError: (e) => {
        if (e instanceof ApiError && e.code === "exists") setError(t("release.details.taken"));
        else if (isConflict(e)) setConflict(true);
        else toastError(e);
      },
    });
  };
  return (
    <Card>
      <Card.Header
        title={t("release.details")}
        headingLevel={2}
        action={
          open ? undefined : (
            <Button
              size="sm"
              onClick={() => {
                setStartRevision(release.revision);
                setConflict(false);
                setOpen(true);
              }}
            >
              {t("release.details.edit")}
            </Button>
          )
        }
      />
      <Card.Body>
        {open ? (
          <form
            className="release-details"
            onSubmit={(e) => {
              e.preventDefault();
              save();
            }}
          >
            <Field label={t("release.details.title")} value={title} onChange={(e) => setTitle(e.target.value)} maxLength={120} />
            {versioned ? (
              <Field
                label={t("release.details.version")}
                value={version}
                onChange={(e) => setVersion(e.target.value)}
                maxLength={40}
                disabled={locked}
                hint={locked ? t("release.details.versionLocked") : undefined}
                error={error ?? undefined}
              />
            ) : null}
            {conflict ? (
              <div className="cluster release-conflict release-error" role="alert" data-testid="details-conflict">
                <span>{t("release.details.conflict")}</span>
                <Button
                  size="sm"
                  onClick={() => {
                    setConflict(false);
                    setOpen(false);
                    void rel.refetch();
                  }}
                >
                  {t("release.notes.reload")}
                </Button>
              </div>
            ) : null}
            <div className="cluster release-actions">
              <Button type="submit" variant="primary" disabled={patch.isPending || conflict}>
                {t("release.details.save")}
              </Button>
              <Button type="button" onClick={() => setOpen(false)}>
                {t("release.notes.cancel")}
              </Button>
            </div>
          </form>
        ) : (
          <dl className="meta-list">
            <dt>{t("release.details.title")}</dt>
            <dd>{release.title}</dd>
            {versioned ? (
              <>
                <dt>{t("release.details.version")}</dt>
                <dd>{release.version ?? t("releases.none")}</dd>
              </>
            ) : null}
          </dl>
        )}
      </Card.Body>
    </Card>
  );
}

/* The headers that sort the tickets of a release (CL-275): they all come with the release, so the browser sorts them. The state is in the URL. */
const TICKET_SORTS = ["key", "name", "kind", "status", "closed"] as const;
const TICKET_COMPARE: Record<(typeof TICKET_SORTS)[number], Compare<ReleaseTicket>> = {
  key: byTicketKey((k) => k.key),
  name: byText((k) => k.title),
  kind: byText((k) => k.kind),
  status: byNumber((k) => STATUSES.indexOf(k.status)),
  closed: byTime((k) => k.closedAt),
};

function Tickets({ release }: { release: Release }) {
  const { t } = useT();
  const { sort, toggle } = useTableSort(TICKET_SORTS);
  const tickets = sortRows(release.tickets, sort, TICKET_COMPARE);
  return (
    <Card className="table-wrap">
      <Card.Header title={t("release.tickets.title")} headingLevel={2} />
      <table className="table" aria-label={t("release.tickets.table")}>
          <thead>
            <tr>
              <SortTh col="key" sort={sort} onSort={toggle}>{t("release.tickets.key")}</SortTh>
              <SortTh col="name" sort={sort} onSort={toggle}>{t("release.tickets.name")}</SortTh>
              <SortTh col="kind" sort={sort} onSort={toggle} className="release-secondary">{t("release.tickets.kind")}</SortTh>
              <SortTh col="status" sort={sort} onSort={toggle}>{t("release.tickets.status")}</SortTh>
              <SortTh col="closed" sort={sort} onSort={toggle} className="release-secondary">{t("release.tickets.closed")}</SortTh>
            </tr>
          </thead>
          <tbody>
            {tickets.map((k: ReleaseTicket) => (
              <tr key={k.id} data-key={k.key}>
                <td className="list-key">{k.key}</td>
                <td className="list-title">
                  <Link to={`/t/${k.key}`}>{k.title}</Link>
                </td>
                <td className="release-secondary">{t(`kind.${k.kind}`)}</td>
                <td>
                  <Chip.Status value={k.status} />
                </td>
                <td className="release-nowrap release-secondary">{k.closedAt ? <Time iso={k.closedAt} /> : t("releases.none")}</td>
              </tr>
            ))}
          </tbody>
      </table>
    </Card>
  );
}

/* CL-610.10: on a phone the tickets are the phone's list rows, not the table. */
function TicketsFor({ phone, release }: { phone: boolean; release: Release }) {
  return phone ? <ReleaseTicketsPhone release={release} /> : <Tickets release={release} />;
}

function Actions({ release, slug }: { release: Release; slug: string }) {
  const { t } = useT();
  const { toast } = useToast();
  const request = useRequestPublish(slug, release.id);
  const withdraw = useWithdrawPublishRequest(slug, release.id);
  const onError = useReleaseError();
  /* A published release has nothing to do here (its delete is at the bottom of the page, DeleteRow); a deleted one neither. */
  if (release.deletedAt || release.state === "published") return null;
  return (
    <div className="cluster release-actions" role="group" aria-label={t("release.actions")} data-testid="release-actions">
      {release.publishRequest ? (
        <>
          <span className="release-notice" role="status">
            {t("release.publish.requested", { name: release.publishRequest.by.displayName, when: formatAgo(t, release.publishRequest.at, { sentence: true }) })}
          </span>
          <Button
            disabled={withdraw.isPending}
            onClick={() => withdraw.mutate(release.revision, { onSuccess: () => toast(t("release.publish.withdrawn")), onError })}
          >
            {t("release.publish.withdraw")}
          </Button>
        </>
      ) : (
        <>
          <Button
            variant="primary"
            disabled={request.isPending}
            onClick={() => request.mutate({ revision: release.revision }, { onSuccess: () => toast(t("release.publish.done"), t("release.publish.doneText")), onError })}
          >
            {t("release.publish")}
          </Button>
          <span className="muted">{t("release.publish.hint")}</span>
        </>
      )}
    </div>
  );
}

/** What a refused release write says: a lost compare-and-swap, no lead to publish, a tagged release; anything else is the usual error toast. */
function useReleaseError() {
  const { t } = useT();
  const { toast, toastError } = useToast();
  return (e: unknown) => {
    if (isConflict(e)) toast(t("release.conflict"));
    else if (e instanceof ApiError && e.code === "no_release_lead") toast(t("release.publish.noLead"));
    else if (e instanceof ApiError && e.code === "release_frozen") toast(t("release.delete.frozen"));
    else toastError(e);
  };
}

/* CL-955: the report of this release was given up after seven days. Everyone reads it; an admin has the button. What is in the way (the plugin removed, the switch off) stands beside a
   button that cannot be pressed, and the server refuses it with the same reason. */
export function ReportGivenUp({ release, slug }: { release: Release; slug: string }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const { isAdmin } = useSession();
  const write = useWriteReleaseReport(slug, release.id);
  const lost = release.reportGivenUp;
  if (!lost) return null;
  const onError = (e: unknown) => {
    const reason = e instanceof ApiError ? (e.detail as { reason?: string } | null)?.reason : undefined;
    const key = `release.report.why.${reason}`;
    if (reason && t(key) !== key) toast(t("common.error"), t(key));
    else toastError(e);
  };
  return (
    <Card data-testid="release-report-given-up">
      <Card.Header title={t("release.report.title")} headingLevel={2} />
      <Card.Body className="stack">
        <p>{t("release.report.givenUp", { date: formatDay(lost.since) })}</p>
        {lost.blocked ? <p className="hint" id="release-report-why">{t(`release.report.why.${lost.blocked}`)}</p> : null}
        {isAdmin ? (
          <div className="cluster">
            <Button
              disabled={write.isPending || lost.blocked !== null}
              aria-describedby={lost.blocked ? "release-report-why" : undefined}
              onClick={() => write.mutate(undefined, { onSuccess: () => toast(t("release.report.written")), onError })}
            >
              {t("release.report.write")}
            </Button>
          </div>
        ) : null}
      </Card.Body>
    </Card>
  );
}

/* The delete, at the bottom of the page and never where the main action sits (CL-610.11; the milestone page's pattern): the button and one sentence on what it does.
   A draft: anyone who may edit; tagged (frozen), an admin only (CL-835: an open publish request is withdrawn first). A published release: an admin only, and its
   page stays as a deleted record. */
export function DeleteRow({ release, slug }: { release: Release; slug: string }) {
  const { t } = useT();
  const navigate = useNavigate();
  const { toast } = useToast();
  const { isAdmin } = useSession();
  const remove = useDeleteRelease(slug, release.id);
  const confirm = useConfirm();
  const onError = useReleaseError();
  // CL-835: the confirmation is bound to the release (id AND revision) it opened for, and to the right to delete it. Another release on screen (the page
  // reuses this row when it moves between releases; it is also keyed by id), a change (a tag recorded meanwhile) or a lost admin role closes it; the delete
  // sends the revision it was asked at, so the server refuses a release that changed under an open question (409).
  const [asked, setAsked] = useState<{ id: string; revision: number } | null>(null);
  const published = release.state === "published";
  const tagged = !published && release.frozen;
  const allowed = isAdmin || (!published && !tagged);
  const current = asked !== null && asked.id === release.id && asked.revision === release.revision && allowed;
  const { open: confirmOpen, close: closeConfirm } = confirm;
  useEffect(() => {
    if (confirmOpen && !current) closeConfirm();
  }, [confirmOpen, current, closeConfirm]);
  if (release.deletedAt || (published && !isAdmin)) return null;
  const frozen = tagged && !isAdmin;
  const ask = () => {
    setAsked({ id: release.id, revision: release.revision });
    confirm.ask();
  };
  return (
    <div className="cluster release-actions" role="group" aria-label={t("release.danger")} data-testid="release-danger">
      {confirm.open && current ? (
        <ConfirmRow
          confirm={confirm}
          question={t(deleteAskKey(published, tagged))}
          disabled={remove.isPending}
          onConfirm={() => {
            if (!current || asked === null) return;
            remove.mutate(asked.revision, {
              onSuccess: () => {
                toast(published ? t("release.tombstone.done") : t("release.delete.done"));
                if (!published) navigate(releasesPath(slug));
              },
              onError,
            });
          }}
        />
      ) : (
        <>
          {frozen ? null : (
            <Button variant="danger" ref={confirm.trigger} aria-describedby="release-delete-hint" onClick={ask}>
              {published ? t("release.tombstone") : t("release.delete")}
            </Button>
          )}
          <span className="muted" id="release-delete-hint">
            {t(deleteHintKey(published, tagged, frozen))}
          </span>
        </>
      )}
    </div>
  );
}

/** The question of the confirmation: a tagged draft says so (an open publish request is withdrawn). */
function deleteAskKey(published: boolean, tagged: boolean): string {
  if (published) return "release.tombstone.ask";
  return tagged ? "release.delete.askTagged" : "release.delete.ask";
}

/** The sentence beside the delete button: why there is none (a tagged draft, not an admin), or what it does. */
function deleteHintKey(published: boolean, tagged: boolean, frozen: boolean): string {
  if (frozen) return "release.delete.adminOnly";
  if (tagged) return "release.delete.taggedHint";
  return published ? "release.tombstone.hint" : "release.delete.hint";
}

/* CL-610.11: a release of a project whose releases feature is off: the shared FeatureOff (the same title, sentence and test id as the Releases list; an admin gets the one Button to the Features settings). */
function ReleaseOff({ slug }: Readonly<{ slug: string }>) {
  const { t } = useT();
  return <FeatureOff slug={slug} title={t("releases.off.title")} text={t("releases.off.text")} testId="releases-off" />;
}

/* CL-474: a Release's cards stack on a phone as they are (header, actions, checklist, notes, details, tickets); under 40rem only its frame changes: the app bar with the section dropdown replaces the header and the tabs. */
export default function ReleasePage() {
  return <ReleaseBody phone={usePageLayout()} />;
}

function ReleaseBody({ phone }: { phone: boolean }) {
  const { t } = useT();
  const { slug = "", id = "" } = useParams();
  const feature = useReleasesFeature(slug);
  const q = useRelease(id);
  const release = q.data?.release;
  const crumbs = useProjectPageCrumbs(slug, { label: t("board.tab.releases"), path: releasesPath(slug) }, release?.title);
  const notFound = q.error instanceof ApiError && q.error.status === 404;
  const off = feature.ready && !feature.enabled;
  const heading = useRef<HTMLHeadingElement>(null);
  const tombstoned = Boolean(release?.deletedAt);
  /* The delete buttons are gone after a tombstone: the focus goes to the release's title. */
  useEffect(() => {
    if (tombstoned) heading.current?.focus();
  }, [tombstoned]);
  return (
    <main data-testid="page-release">
      <div className="page">
        {phone ? <ProjectBarOnly slug={slug} current="releases" /> : <><ProjectTabs slug={slug} search="" current="releases" /></>}
        {feature.failed && !feature.enabled ? (
          <Card.State role="alert" data-testid="releases-feature-error">
            {t("releases.featureError")}
          </Card.State>
        ) : off ? (
          <ReleaseOff slug={slug} />
        ) : notFound ? (
          <Notice title={t("release.notFound.title")} text={t("release.notFound.text")} way={{ label: t("release.notFound.back"), to: releasesPath(slug) }} alert={false} />
        ) : q.isError ? (
          <Card.State role="alert">
            {t("release.loadError")}
          </Card.State>
        ) : release ? (
          <div className="release-grid">
            <header className="page-header page-header-flush">
              <div>
                <Crumbs items={crumbs} />
                <h2 className="page-title" data-testid="release-title" ref={heading} tabIndex={-1}>
                  {release.title}
                </h2>
                <div className="release-head">
                  <Chip>{releaseName(t, release)}</Chip>
                  <ReleaseStateChip release={release} />
                  <Link to={`/t/${release.carrier.key}`}>{t("release.discussion", { key: release.carrier.key })}</Link>
                  <Chip>{t("release.lead", { name: release.requestedLead.displayName })}</Chip>
                  <Chip>{t(release.ticketCount === 1 ? "release.tickets.one" : "release.tickets", { n: release.ticketCount })}</Chip>
                  {release.publishedAt ? (
                    <span className="muted">
                      {t("release.publishedAt", { when: formatAgo(t, release.publishedAt, { sentence: true }) })}
                      {release.publishedBy ? ` ${t("release.by", { name: release.publishedBy.displayName })}` : ""}
                    </span>
                  ) : null}
                </div>
              </div>
            </header>
            {release.state === "published" && !release.deletedAt ? (
              <Card className="release-notice-card" data-testid="release-published" role="status">
                <Card.Body>
                  <p>{t("release.published.text", { key: release.carrier.key })}</p>
                </Card.Body>
              </Card>
            ) : null}
            <ReportGivenUp key={`report-${release.id}`} release={release} slug={slug} />
            <Actions release={release} slug={slug} />
            <Checklist release={release} />
            <Notes release={release} slug={slug} />
            <Details release={release} slug={slug} />
            <TicketsFor phone={phone} release={release} />
            <DeleteRow key={release.id} release={release} slug={slug} />
          </div>
        ) : (
          <Card.State>{t("releases.make.loading")}</Card.State>
        )}
      </div>
    </main>
  );
}
