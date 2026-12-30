/* Project page, History card: the project's audit events (project, repo and label changes), newest first, each with who, when and
   what changed (old → new). Paged by cursor. It refreshes by itself: every project, repo or label event on the stream
   invalidates its query (state/events.tsx). */
import type { ProjectHistoryItem } from "../../../api/types";
import { useT } from "../../../i18n";
import { Avatar } from "../../Avatar";
import { faceOf, whoDid } from "../../bubbles/whoAsks";
import { Button, Card } from "../../primitives";
import { usePrincipals } from "../../../api/principals";
import { useProjectHistory } from "../../../api/projects";
import { Time } from "../../Time";

const FIELDS = new Set(["name", "key", "leadId", "herdrSession", "color", "icon", "description", "releaseScheme", "releaseRepo", "appNote", "rootFolder", "extraFolders"]);
const TYPES = new Set([
  "project.created", "project.updated", "project.reordered", "project.archived", "project.restored",
  "repo.created", "repo.updated", "repo.retired", "repo.unretired", "label.created", "label.updated", "label.deleted",
]);
const MAX_VALUE = 80;

type Translate = (key: string, vars?: Record<string, string | number>) => string;

/** A stored value in words: nothing is "none" (an empty list too), a list of texts reads as its items, long text is cut,
    everything else as it is. */
function show(t: Translate, v: unknown): string {
  if (v === null || v === undefined || v === "" || (Array.isArray(v) && v.length === 0)) return t("project.history.none");
  const list = Array.isArray(v) && v.every((item) => typeof item === "string");
  const text = typeof v === "string" ? v : list ? (v as string[]).join(", ") : JSON.stringify(v);
  return text.length > MAX_VALUE ? `${text.slice(0, MAX_VALUE)}…` : text;
}

function Row({ item, names }: { item: ProjectHistoryItem; names: Map<string, string> }) {
  const { t } = useT();
  /* A lead is stored as an id; an agent reads as who did it, a person as the display name (the id when it is not known). */
  const value = (field: string, v: unknown) => {
    if (field !== "leadId" || typeof v !== "string") return show(t, v);
    const agent = item.leads[v];
    return agent ? whoDid(t, agent) : show(t, names.get(v) ?? v);
  };
  const actor = whoDid(t, item.actor);
  const known = TYPES.has(item.type);
  const what = known ? t(`project.history.type.${item.type}`, { actor }) : t("project.history.other", { actor, type: item.type });
  return (
    <li className="event-line history-row" data-testid="project-history-item" data-type={item.type}>
      <Avatar kind={item.actor.kind} name={faceOf(item.actor)} size="xs" />
      <span>
        {what} · <Time iso={item.ts} />
        {item.changed.length > 0 ? (
          <ul className="history-changes">
            {item.changed.map((field) => (
              <li key={field}>
                <strong>{FIELDS.has(field) ? t(`project.history.field.${field}`) : field}</strong>{" "}
                {item.type === "project.created" ? value(field, item.new[field]) : t("project.history.change", { old: value(field, item.old[field]), new: value(field, item.new[field]) })}
              </li>
            ))}
          </ul>
        ) : null}
      </span>
    </li>
  );
}

export function History({ slug }: { slug: string }) {
  const { t } = useT();
  const q = useProjectHistory(slug);
  const names = new Map((usePrincipals().data?.principals ?? []).map((p) => [p.id, p.displayName]));
  const items = q.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <Card as="section" aria-labelledby="history-title" data-testid="project-history">
      <Card.Header title={t("project.history")} titleId="history-title" />
      {q.isPending ? <Card.State role="status">{t("common.loading")}</Card.State> : null}
      {q.isError ? <Card.State role="alert">{t("project.history.loadError")}</Card.State> : null}
      {q.isSuccess && items.length === 0 ? <Card.State>{t("project.history.empty")}</Card.State> : null}
      {items.length > 0 ? (
        <Card.Body>
          <ol className="thread" aria-labelledby="history-title">
            {items.map((i) => <Row key={i.seq} item={i} names={names} />)}
          </ol>
          {q.hasNextPage ? (
            <Button size="sm" disabled={q.isFetchingNextPage} onClick={() => void q.fetchNextPage()}>{t("project.history.more")}</Button>
          ) : null}
        </Card.Body>
      ) : null}
    </Card>
  );
}
