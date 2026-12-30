/* History tab: ticket_history rows, newest first, paged by cursor ("Load more"). */
import type { HistoryItem } from "../../api/types";
import { useT } from "../../i18n";
import { Avatar } from "../Avatar";
import { faceOf, whoDid } from "../bubbles/whoAsks";
import { Button } from "../primitives";
import { useHistory } from "../../api/tickets";
import { Time } from "../Time";
import { formatFuture } from "../../lib/time";
import { fmtSize } from "./format";

const ENUM_FIELDS = new Set(["status", "priority", "kind"]);
/* Events without a before/after: the field name is the whole sentence. */
const EVENT_FIELDS = new Set(["comment.edited", "comment.deleted", "link.added", "link.removed", "attachment.added", "body"]);

/* A transfer between milestones is two `milestone` rows of one write (out of A, then into B) with the same actor and instant;
   here they read as one line "moved from A to B". The list is newest first, so the "into B" row comes right before "out of A". */
const isMilestoneRef = (v: unknown): v is { id: string } => Boolean(v) && typeof v === "object";
export function mergeTransfers(items: HistoryItem[]): HistoryItem[] {
  const out: HistoryItem[] = [];
  for (let i = 0; i < items.length; i += 1) {
    const into = items[i];
    const from = items[i + 1];
    if (
      from !== undefined &&
      into.field === "milestone" &&
      from.field === "milestone" &&
      !isMilestoneRef(into.old) &&
      isMilestoneRef(into.new) &&
      isMilestoneRef(from.old) &&
      !isMilestoneRef(from.new) &&
      into.actor.id === from.actor.id &&
      Math.abs(Date.parse(into.ts) - Date.parse(from.ts)) <= 5_000
    ) {
      out.push({ ...into, old: from.old });
      i += 1;
    } else out.push(into);
  }
  return out;
}

function useFormatValue() {
  const { t } = useT();
  return (field: string, v: unknown): string => {
    if (v === null || v === undefined || v === "") return t("ticket.history.none");
    if (typeof v === "string") {
      if (ENUM_FIELDS.has(field)) {
        const key = `${field}.${v}`;
        const label = t(key);
        return label === key ? v : label;
      }
      return v;
    }
    if (Array.isArray(v)) return v.map((x) => (typeof x === "object" && x ? String((x as { name?: string }).name ?? JSON.stringify(x)) : String(x))).join(", ") || t("ticket.history.none");
    if (typeof v === "object") return String((v as { displayName?: string; name?: string }).displayName ?? (v as { name?: string }).name ?? JSON.stringify(v));
    return String(v);
  };
}

/* `relation` (CL-44): `{blockedBy, until}` on the blocked ticket, `{blocking, until}` on the blocker; new = added, old = removed. */
function relationLine(t: (key: string, vars?: Record<string, string>) => string, value: { blockedBy?: string; blocking?: string }, added: boolean): string {
  if (value.blockedBy) return t(added ? "ticket.history.relationBlockedBy" : "ticket.history.relationUnblockedBy", { key: value.blockedBy });
  return t(added ? "ticket.history.relationBlocking" : "ticket.history.relationUnblocking", { key: value.blocking ?? "" });
}

/* `subtask` (CL-123), on the PARENT: created = `{key, title}`; assigned = `{key, assignee}`; moved = `{key, status}` (old and new). */
function subtaskLine(t: (key: string, vars?: Record<string, string>) => string, item: HistoryItem): string {
  const side = (item.new ?? item.old ?? {}) as { key?: string; title?: string; assignee?: string | null; status?: string };
  const before = (item.old ?? {}) as { assignee?: string | null; status?: string };
  const key = side.key ?? "";
  if (item.old === null || item.old === undefined) return t("ticket.history.subtaskCreated", { key, title: side.title ?? "" });
  if ("assignee" in side)
    return t(side.assignee ? "ticket.history.subtaskAssigned" : "ticket.history.subtaskUnassigned", { key, assignee: String(side.assignee ?? "") });
  const label = (v?: string) => (v === undefined ? "" : t(`status.${v}`) === `status.${v}` ? v : t(`status.${v}`));
  return t("ticket.history.subtaskMoved", { key, old: label(before.status), new: label(side.status) });
}

/** `short`: on one line that is cut, where a long shown name would push away what was done: an agent has its fixed name only. */
export function HistoryLine({ item, testId = "history-item", short = false }: { item: HistoryItem; testId?: string; short?: boolean }) {
  const { t, lang } = useT();
  const fmt = useFormatValue();
  const fieldKey = `ticket.history.field.${item.field}`;
  const known = t(fieldKey);
  const field = known === fieldKey ? item.field : known;
  const isEvent = EVENT_FIELDS.has(item.field);
  const releaseName = (v: unknown) => (v && typeof v === "object" ? String((v as { label?: string }).label ?? "") : "");
  /* `milestone` carries `{id, key, title}` on the side that has one; `held` is a boolean (true: prepared). */
  const milestoneKey = (v: unknown) => (v && typeof v === "object" ? String((v as { key?: string }).key ?? "") : String(v ?? ""));
  const hasOld = item.old !== null && item.old !== undefined && item.old !== "";
  const hasNew = item.new !== null && item.new !== undefined && item.new !== "";
  let what: string;
  /* `archived` is false → true (archived) or true → false (unarchived); `release` carries `{id, label}` on the side that has one. */
  if (item.field === "archived") what = t(item.new === true ? "ticket.history.archived" : "ticket.history.unarchived");
  else if (item.field === "release") what = hasNew ? t("ticket.history.releaseAdded", { release: releaseName(item.new) }) : t("ticket.history.releaseRemoved", { release: releaseName(item.old) });
  else if (item.field === "resolution")
    what = hasNew ? t("ticket.history.rejected", { reason: String((item.new as { reason?: string }).reason ?? "") }) : t("ticket.history.rejectionCleared");
  else if (item.field === "subtask") what = subtaskLine(t, item);
  else if (item.field === "parked") {
    const p = (item.new ?? {}) as { until?: string; reason?: string };
    what = hasNew ? t("ticket.history.parked", { until: p.until ? formatFuture(t, p.until, { lang, sentence: true }) : "", reason: p.reason ?? "" }) : t("ticket.history.unparked");
  } else if (item.field === "attachment.removed") {
    const file = (item.old ?? {}) as { filename?: string; size?: number };
    what = t("ticket.history.fileRemoved", { name: file.filename ?? "", size: fmtSize(file.size ?? 0) });
  } else if (item.field === "comment.erased") {
    const { what: part } = (item.new ?? {}) as { what?: string };
    what = t(`ticket.history.erased.${part === "older" || part === "question" ? part : "text"}`);
  } else if (item.field === "park_kept") what = t("ticket.history.parkKept", { old: String(item.old ?? ""), new: String(item.new ?? "") });
  else if (item.field === "held") what = t(item.new === true ? "ticket.history.prepared" : "ticket.history.released");
  else if (item.field === "milestone") {
    const hasOldMs = item.old !== null && item.old !== undefined;
    const hasNewMs = item.new !== null && item.new !== undefined;
    what =
      hasOldMs && hasNewMs
        ? t("ticket.history.milestoneMoved", { old: milestoneKey(item.old), new: milestoneKey(item.new) })
        : hasNewMs
          ? t("ticket.history.milestoneAdded", { milestone: milestoneKey(item.new) })
          : t("ticket.history.milestoneRemoved", { milestone: milestoneKey(item.old) });
  } else if (item.field === "relation") what = relationLine(t, (hasNew ? item.new : item.old) as { blockedBy?: string; blocking?: string }, hasNew);
  else if (isEvent) what = field;
  else if (hasOld && hasNew) what = t("ticket.history.changed", { field, old: fmt(item.field, item.old), new: fmt(item.field, item.new) });
  else if (hasNew) what = t("ticket.history.set", { field, new: fmt(item.field, item.new) });
  else what = t("ticket.history.cleared", { field, old: fmt(item.field, item.old) });
  return (
    <li className="event-line" data-testid={testId}>
      <Avatar kind={item.actor.kind} name={faceOf(item.actor)} size="xs" />
      <span>
        <strong>{whoDid(t, short ? { ...item.actor, displayName: faceOf(item.actor) } : item.actor)}</strong> {what} · <Time iso={item.ts} kind="moment" />
      </span>
    </li>
  );
}

export function HistoryTab({ ticketRef }: { ticketRef: string }) {
  const { t } = useT();
  const q = useHistory(ticketRef, true);
  if (q.isPending) return <p className="muted" role="status">{t("common.loading")}</p>;
  if (q.isError) return <p role="alert">{t("ticket.activity.loadFailed")}</p>;
  const items = mergeTransfers(q.data.pages.flatMap((p) => p.history));
  return (
    <div>
      {items.length === 0 ? <p className="muted">{t("ticket.history.empty")}</p> : null}
      <ol className="thread" data-testid="history">
        {items.map((h, i) => (
          <HistoryLine key={`${h.ts}-${h.field}-${i}`} item={h} />
        ))}
      </ol>
      {q.hasNextPage ? (
        <Button size="sm" className="section-gap" disabled={q.isFetchingNextPage} onClick={() => void q.fetchNextPage()}>
          {t("ticket.activity.more")}
        </Button>
      ) : null}
    </div>
  );
}
