/* The ticket page's watchdog notice (Card variant `notice`, `data-state` = stalled | attention): why the ticket is flagged
   and what was done about it. Stalled shows since when, the reminders and the coordinator's part; attention names the agent. */
import type { StallDetail, Ticket } from "../../api/types";
import { useT } from "../../i18n";
import { Card, Chip } from "../primitives";
import { quietMinutes, useMinuteNow } from "./format";
import { formatMoment, formatDuration } from "../../lib/time";
import { Time } from "../Time";

export function StallNotice({ ticket, stall, names }: { ticket: Pick<Ticket, "assignee">; stall: StallDetail; names?: ReadonlyMap<string, string> }) {
  const { t, lang } = useT();
  const attention = stall.state === "attention";
  const now = useMinuteNow();
  const duration = formatDuration(t, quietMinutes(stall.quietSince, now));
  const recipient = stall.deliveryRecipientId ? (names?.get(stall.deliveryRecipientId) ?? stall.deliveryRecipientId) : null;
  /* Only the coordinator's real notification outcome: null means there is no notification (W4a), so the row is not shown. */
  const escalation = stall.escalationOutcome ? t(`watchdog.notice.escalation.${stall.escalationOutcome}`) : null;
  return (
    <Card as="section" variant="notice" state={stall.state} aria-labelledby="stall-notice-title" data-testid="stall-notice">
      <Card.Body>
        <div className="notice-text">
          <p className="notice-title" id="stall-notice-title">
            {attention ? (
              <Chip.Attention>{t("watchdog.notice.attention.title")}</Chip.Attention>
            ) : (
              <Chip.Stalled>{t("watchdog.chip.stalled", { duration })}</Chip.Stalled>
            )}
            <span>
              {attention
                ? t("watchdog.notice.attention.text", { agent: ticket.assignee?.displayName ?? "" })
                : t("watchdog.notice.stalled.text", { since: formatMoment(stall.quietSince, { lang }) })}
            </span>
          </p>
          <dl className="notice-facts">
            <div>
              <dt>{t(attention ? "watchdog.notice.fact.detected" : "watchdog.notice.fact.since")}</dt>
              <dd><Time iso={attention ? stall.detectedAt : stall.quietSince} kind="moment" /></dd>
            </div>
            {attention ? null : (
              <>
                <div>
                  <dt>{t("watchdog.notice.fact.nudges")}</dt>
                  <dd data-testid="stall-nudges">{stall.nudges}</dd>
                </div>
                {recipient ? (
                  <div>
                    <dt>{t("watchdog.notice.fact.recipient")}</dt>
                    <dd>{recipient}</dd>
                  </div>
                ) : null}
              </>
            )}
            {escalation ? (
              <div>
                <dt>{t("watchdog.notice.fact.escalation")}</dt>
                <dd data-testid="stall-escalation">{escalation}</dd>
              </div>
            ) : null}
          </dl>
        </div>
      </Card.Body>
    </Card>
  );
}
