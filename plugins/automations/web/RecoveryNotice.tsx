/* CL-860: what an admin sees when the automations plugin is not there: the rules are paused, how many events wait, and the events that were missed, each to be dismissed. Nothing is drawn while there is nothing to say. */
import { Button, Card, Chip, formatDay, LoadError, type MissedAutomationOut, useState, useT, useToast } from "@crewhub/plugin-sdk/pages";
import { useAutomationRecovery, useDismissMissed } from "./api";

const SHOWN = 3;
const MOMENTS: Record<string, string> = {
  moved: "automations.recovery.moved",
  created: "automations.moment.created",
  assigned: "automations.moment.assigned",
  archived: "automations.moment.archived",
  release_published: "automations.moment.release",
};

export function RecoveryNotice({ slug }: Readonly<{ slug: string }>) {
  const { t } = useT();
  const { toastError } = useToast();
  const query = useAutomationRecovery(slug);
  const dismiss = useDismissMissed(slug);
  const [asking, setAsking] = useState<number>();
  const [all, setAll] = useState(false);
  if (query.isError) return <LoadError query={query} what={t("automations.recovery.loadError")} />;
  const found = query.data?.recovery;
  if (!found || (!found.paused && !found.waiting && !found.missed.length)) return null;
  const { paused, waiting, firstExpires, missed, revision } = found;
  const title = t(paused ? "automations.recovery.paused" : waiting ? "automations.recovery.pending" : "automations.recovery.missed");
  const confirm = (sequence: number) => {
    setAsking(undefined);
    dismiss.mutate({ sequence, revision }, { onError: toastError });
  };
  const row = (item: MissedAutomationOut) => (
    <li key={item.sequence}>
      <span>{item.ticket ? <strong>{item.ticket} · </strong> : null}{t(MOMENTS[item.moment] ?? item.moment)} · {t(`automations.recovery.${item.reason}`)}</span>
      {asking === item.sequence ? (
        <span className="automation-recovery-controls">
          <Button size="sm" variant="ghost" onClick={() => setAsking(undefined)}>{t("automations.recovery.cancel")}</Button>
          <Button size="sm" disabled={dismiss.isPending} onClick={() => confirm(item.sequence)}>{t("automations.recovery.confirm")}</Button>
        </span>
      ) : (
        <Button size="sm" variant="ghost" aria-label={t("automations.recovery.dismissLabel", { n: item.sequence })} disabled={dismiss.isPending} onClick={() => setAsking(item.sequence)}>{t("automations.recovery.dismiss")}</Button>
      )}
    </li>
  );
  return (
    <Card as="section" variant="notice" state="attention" aria-label={title} data-testid="automation-recovery">
      <Card.Body>
        <div className="automation-recovery">
          {paused || waiting ? (
            <div>
              <div className="automation-recovery-controls">
                <strong role={paused ? "alert" : "status"}>{title}</strong>
                {waiting ? <Chip>{t("automations.recovery.waiting", { n: waiting })}</Chip> : null}
              </div>
              {paused ? <p>{t("automations.recovery.explain")}</p> : null}
              {waiting && firstExpires ? <p><strong>{t("automations.recovery.until", { date: formatDay(firstExpires) })}</strong></p> : null}
              {waiting ? <p className="muted text-sm">{t("automations.recovery.resume")}</p> : null}
            </div>
          ) : null}
          {missed.length ? (
            <div>
              <strong>{t("automations.recovery.missed")}</strong>
              <p className="muted text-sm">{t("automations.recovery.reason")}</p>
              <ul aria-label={t("automations.recovery.missed")}>{(all ? missed : missed.slice(0, SHOWN)).map(row)}</ul>
              {missed.length > SHOWN ? (
                <div><Button size="sm" variant="ghost" aria-expanded={all} onClick={() => setAll(!all)}>{all ? t("automations.recovery.collapse") : t("automations.recovery.review", { n: missed.length })}</Button></div>
              ) : null}
            </div>
          ) : null}
        </div>
      </Card.Body>
    </Card>
  );
}
