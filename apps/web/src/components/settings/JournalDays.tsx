/* The days that the record of changes has watched, for the switch of the project roles (admins, until it is on). It only counts, so it is folded in here
   and not under "Needs attention": what somebody has to look at stands there. Primitives only. */
import { useWriteJournal } from "../../api/dashboard";
import { useT } from "../../i18n";
import { formatLongDay } from "../../lib/time";
import { Card } from "../primitives";

export function JournalDays() {
  const { t, lang } = useT();
  const journal = useWriteJournal(true).data;
  const days = journal?.days;
  if (!days) return null;
  const lines = [
    [t("watchdog.days.what")],
    [
      t("watchdog.days.count", { good: days.good, needed: days.needed }),
      days.good < days.needed ? t("watchdog.days.needed", { n: days.needed - days.good }) : "",
      t("watchdog.days.uncovered", { n: days.uncovered }),
    ],
    [t("watchdog.days.rule")],
    [
      journal.unknown?.length ? t("watchdog.days.word") : "",
      t("watchdog.days.setup", { n: days.setup }),
      days.stopped ? t("watchdog.days.stopped", { day: formatLongDay(days.stopped, lang), why: t(`watchdog.days.why.${days.why ?? "unreadable"}`) }) : "",
    ],
    [t("watchdog.days.honest"), t("watchdog.days.replaced")],
  ];
  return (
    <Card variant="accordion" data-testid="journal-days">
      <Card.Summary>{t("watchdog.days.title", { good: days.good, needed: days.needed })}</Card.Summary>
      <Card.Body className="stack">{lines.map((line, n) => <p key={n}>{line.filter(Boolean).join(" ")}</p>)}</Card.Body>
    </Card>
  );
}
