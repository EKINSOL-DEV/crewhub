/* Dashboard "Stalled" card (admins): stalled and needs-attention tickets from GET /api/watchdog, and one line when the watchdog
   cannot see (probe quiet, stopped, off, last tick failed) or the write journal went off by a fault, the project roles cannot be read, or a project has no first version of them. Each row is a navigation link to the ticket. */
import { Link } from "react-router-dom";
import { useT } from "../../i18n";
import { Avatar } from "../Avatar";
import { useProjectsAuthed } from "../board/queries";
import { useNoFirstVersion, useRolesUnreadable, useWatchdog, useWriteJournal } from "../../api/dashboard";
import { Card, Chip } from "../primitives";
import { NoFirstVersion } from "./NoFirstVersion";
import { quietMinutes, useMinuteNow } from "./format";
import { formatDuration, formatLongDay, formatMomentSentence } from "../../lib/time";

export type MonitoringProblem = "off" | "stopped" | "unavailable" | "partial" | "error";

/* `monitoring` is `ok`, `unavailable:<reason>` (no usable snapshot) or `partial:<n>/<m>` (n of m candidates nobody could look at). */
export function monitoringProblem(w: { monitoring: string; stopped: boolean; mode: string; lastError: string | null }): MonitoringProblem | null {
  if (w.mode === "off") return "off";
  if (w.stopped) return "stopped";
  if (w.monitoring.startsWith("partial:")) return "partial";
  if (w.monitoring !== "ok") return "unavailable";
  if (w.lastError) return "error";
  return null;
}

const ROLES = { on: "watchdog.card.rolesOn", log: "watchdog.card.rolesLog", unreadable: "watchdog.card.rolesUnreadable" } as const;

/* For the switch of the roles (admins, until it is on): the days that count, and why the count stopped. It shows; people decide. */
function JournalDays({ journal: { days, unknown } }: { journal: NonNullable<ReturnType<typeof useWriteJournal>["data"]> }) {
  const { t, lang } = useT();
  const day = (value: string) => formatLongDay(value, lang);
  return (
    <>
      {days?.differs ? <Card.State role="status">{t("watchdog.days.differs", { day: day(days.differs) })}</Card.State> : null}
      {days?.tooSlow ? <Card.State role="status">{t("watchdog.days.tooSlow")}</Card.State> : null}
      {days ? (
        <Card.State data-testid="journal-days">
          {[
            [
              t("watchdog.days.count", { good: days.good, needed: days.needed }),
              days.good < days.needed ? t("watchdog.days.needed", { n: days.needed - days.good }) : "",
              t("watchdog.days.uncovered", { n: days.uncovered }),
            ],
            [t("watchdog.days.rule")],
            [
              unknown?.length ? t("watchdog.days.word") : "",
              t("watchdog.days.setup", { n: days.setup }),
              days.stopped ? t("watchdog.days.stopped", { day: day(days.stopped), why: t(`watchdog.days.why.${days.why ?? "unreadable"}`) }) : "",
              t("watchdog.days.honest"),
              t("watchdog.days.replaced"),
            ],
          ].map((line, n) => <div key={n}>{line.filter(Boolean).join(" ")}</div>)}
        </Card.State>
      ) : null}
    </>
  );
}

export function StalledList({ enabled }: { enabled: boolean }) {
  const { t, lang } = useT();
  const q = useWatchdog(enabled);
  const journal = useWriteJournal(enabled).data;
  const roles = useRolesUnreadable(enabled).data;
  const unversioned = useNoFirstVersion(enabled).data;
  const projects = useProjectsAuthed().data?.projects ?? [];
  const now = useMinuteNow();
  if (!enabled) return null;
  const w = q.data;
  const problem = w ? monitoringProblem(w) : null;
  const reasonKey = w?.monitoring.startsWith("unavailable:") ? w.monitoring.slice("unavailable:".length) : "";
  const reason = t(["snapshot_missing", "snapshot_stale", "off"].includes(reasonKey) ? `watchdog.reason.${reasonKey}` : "watchdog.reason.other");
  const partial = /^partial:(\d+)\/(\d+)$/.exec(w?.monitoring ?? "")?.slice(1) ?? ["?", "?"];
  const open = w?.open ?? [];
  return (
    <Card as="section" id="stalled" aria-labelledby="stalled-title" data-testid="stalled-card">
      <Card.Header
        title={<>{t("watchdog.card.title")} {open.length ? <span className="badge badge-accent" data-testid="stalled-count">{open.length}</span> : null}</>}
        titleId="stalled-title"
      />
      {q.isError ? <Card.State role="alert">{t("watchdog.card.loadError")}</Card.State> : null}
      {problem ? (
        <Card.State role="status" data-testid="watchdog-unavailable" data-problem={problem}>
          {problem === "off" ? t("watchdog.card.off") : null}
          {problem === "stopped" ? t("watchdog.card.stopped") : null}
          {problem === "unavailable" ? (reasonKey === "snapshot_missing" ? t("watchdog.card.noProbe") : t("watchdog.card.unavailable", { reason })) : null}
          {problem === "partial" ? t("watchdog.card.partial", { n: partial[0], m: partial[1] }) : null}
          {problem === "error" ? t("watchdog.card.error", { error: w?.lastError ?? "" }) : null}
        </Card.State>
      ) : null}
      {journal?.state === "failed" ? (
        <Card.State role="status" data-testid="journal-failed">
          {t(journal.shape ? "watchdog.card.journalShape" : journal.table ? "watchdog.card.journalTable" : "watchdog.card.journal", { since: formatMomentSentence(t, journal.since ?? "", { lang }), table: journal.table ?? "" })}
        </Card.State>
      ) : null}
      {roles ? (
        <Card.State role="status" data-testid="roles-unreadable">
          {t(ROLES[roles.position], { time: formatMomentSentence(t, roles.since, { lang }) })}
        </Card.State>
      ) : null}
      {journal?.state === "on" && journal.unwatched ? (
        <Card.State role="status" data-testid="journal-unwatched">{t(journal.unwatched === 1 ? "watchdog.card.journalUnwatched.one" : "watchdog.card.journalUnwatched.other", { n: journal.unwatched })}</Card.State>
      ) : null}
      {journal?.unknown?.length ? (
        <Card.State role="status" data-testid="journal-unknown">{t("watchdog.card.journalUnknown", { names: journal.unknown.join(", ") })}</Card.State>
      ) : null}
      {journal ? <JournalDays journal={journal} /> : null}
      {unversioned ? <NoFirstVersion found={unversioned} /> : null}
      {q.isSuccess && open.length === 0 && journal?.state !== "failed" && !roles && !unversioned ? <Card.State>{t("watchdog.card.empty")}</Card.State> : null}
      <ul className="list" data-testid="stalled-list">
        {open.map(({ ticket: k, stall }) => (
          <li key={k.id}>
            <Link className="row" to={`/t/${k.key}`} data-state={stall.state}>
              {stall.state === "attention" ? (
                <Chip.Attention>{t("watchdog.chip.attention")}</Chip.Attention>
              ) : (
                <Chip.Stalled>{t("watchdog.chip.stalled", { duration: formatDuration(t, quietMinutes(stall.quietSince, now)) })}</Chip.Stalled>
              )}
              <span className="row-title">
                {k.title}
                <span className="row-sub">{k.key} · {projects.find((p) => p.slug === k.project.slug)?.name ?? k.project.key}</span>
              </span>
              <span className="row-hide-sm">{k.assignee ? <Avatar kind={k.assignee.kind} name={k.assignee.displayName} /> : null}</span>
            </Link>
          </li>
        ))}
      </ul>
      {(w?.parked ?? 0) > 0 ? (
        <Card.State data-testid="stalled-parked">{t(w!.parked === 1 ? "watchdog.card.parkedOne" : "watchdog.card.parkedMany", { n: String(w!.parked) })}</Card.State>
      ) : null}
    </Card>
  );
}
