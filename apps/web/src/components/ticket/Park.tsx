/* CL-159: a ticket parked until a time, with a reason (the stalled check is silent until then). The chip (page and card), the notice on the
   ticket page with Unpark, the Park dialog, and the two writes. A person parks; the server refuses the assignee alone and says why. All of it
   is the existing primitives (Chip, Card variant notice, the card-dialog, Field, Button); no new component. */
import { useId, useState } from "react";
import { ApiError } from "../../api/client";
import type { ParkOut, Ticket } from "../../api/types";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Button, Card, Chip, Field, useCardDialog } from "../primitives";
import { inRange, isParkStatus, MAX_PARK_MS, MIN_PARK_MS, parkHolds, parseLocal, presetsFor, presetTime, REASON_MAX, REASON_MIN, toLocalValue, type ParkPreset } from "./parkLogic";
import { useMinuteNow } from "../watchdog/format";
import { usePark, useUnpark } from "../../api/tickets";
import { formatMoment, formatFuture } from "../../lib/time";

const clock = () => new Date(); // read when a press is handled, never while rendering

/** The park to show: Planned or In progress (CL-766), and set. (`active` says whether its end is still ahead.) */
export const parkOf = (t: Pick<Ticket, "status" | "parked" | "archivedAt">): ParkOut | null => (isParkStatus(t.status) && !t.archivedAt && t.parked ? t.parked : null);

/** Why the server refused, in words. */
export function parkRefusalKey(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.code === "park_by_assignee") return "ticket.park.refused.assignee";
    if (e.code === "version_conflict") return "ticket.park.refused.conflict";
    if (e.code === "not_in_progress") return "ticket.park.refused.notInProgress";
    if (e.code === "validation_error") {
      const field = (e.detail as { field?: string } | null)?.field;
      if (field === "until") return "ticket.park.refused.range";
      if (field === "reason") return "ticket.park.refused.reason";
    }
    if (e.status === 403) return "ticket.park.refused.forbidden";
  }
  return "ticket.park.refused";
}

/** The chip: "Parked until 3 Oct, 08:00" while it holds; nothing once the end has passed (the notice then says so). */
export function ParkChip({ parked }: { parked: ParkOut | null }) {
  const { t, lang } = useT();
  const now = useMinuteNow();
  if (!parked || !parkHolds(parked, now)) return null;
  const until = formatFuture(t, parked.until, { lang, sentence: true });
  return (
    <Chip icon={<Icon name="clock" size="sm" />} data-testid="park-chip" title={t("ticket.park.chipHint", { reason: parked.reason })}>
      {t("ticket.park.chip", { until })}
    </Chip>
  );
}

/** The notice on the ticket page: until when, by whom, why; for the new assignee of a kept park, that too. Unpark is one press. */
export function ParkNotice({ ticket, canUnpark }: { ticket: Ticket; canUnpark: boolean }) {
  const { t, lang } = useT();
  const parked = parkOf(ticket);
  const unpark = useUnpark(ticket.key);
  const now = useMinuteNow();
  if (!parked) return null;
  const holds = parkHolds(parked, now);
  const by = parked.by?.displayName ?? "";
  return (
    <Card as="section" variant="notice" aria-labelledby="park-notice-title" data-testid="park-notice" data-active={holds ? "" : undefined}>
      <Card.Body>
        <div className="notice-text">
          <p className="notice-title" id="park-notice-title">
            <span>{holds ? t("ticket.park.title", { until: formatFuture(t, parked.until, { lang, sentence: true }) }) : t("ticket.park.ended", { until: formatMoment(parked.until, { lang }) })}</span>
          </p>
          <dl className="notice-facts">
            <div>
              <dt>{t("ticket.park.reason")}</dt>
              <dd data-testid="park-reason">{parked.reason}</dd>
            </div>
            <div>
              <dt>{t("ticket.park.by")}</dt>
              <dd>{t("ticket.park.byLine", { name: by, at: formatMoment(parked.at, { lang }) })}</dd>
            </div>
            {parked.keptFor ? (
              <div>
                <dt>{t("ticket.park.kept")}</dt>
                <dd data-testid="park-kept">{t("ticket.park.keptText", { name: parked.keptFor.displayName })}</dd>
              </div>
            ) : null}
          </dl>
          <p className="hint">{t(holds ? "ticket.park.silent" : "ticket.park.flagging")}</p>
        </div>
        {canUnpark ? (
          <div className="notice-actions">
            <Button size="sm" disabled={unpark.isPending} data-testid="unpark" onClick={() => unpark.mutate(ticket.version)}>{t("ticket.park.unpark")}</Button>
          </div>
        ) : null}
        {unpark.isError ? <p className="hint" role="alert">{t(parkRefusalKey(unpark.error))}</p> : null}
      </Card.Body>
    </Card>
  );
}

/** The Park dialog: an end (a preset or an exact time) and a required reason. */
export function ParkDialog({ ticket, onClose }: { ticket: Ticket; onClose: () => void }) {
  const { t } = useT();
  const titleId = useId();
  const park = usePark(ticket.key);
  const [now] = useState(clock); // when the dialog was opened: the presets and the range are judged from it
  const presets = presetsFor(now);
  const [preset, setPreset] = useState<ParkPreset>(presets[0] ?? "custom");
  const [custom, setCustom] = useState(() => toLocalValue(new Date(now.getTime() + 2 * 3_600_000)));
  const [reason, setReason] = useState(ticket.parked?.reason ?? "");
  const [tried, setTried] = useState(false);
  const [tooSoon, setTooSoon] = useState(false); // the end chosen is no longer 5 minutes to 7 days ahead, as of the press
  const dialog = useCardDialog({ onClose });
  const clean = reason.trim().replace(/\s+/g, " ");
  const reasonOk = clean.length >= REASON_MIN && clean.length <= REASON_MAX;
  const submit = () => {
    if (park.isPending) return;
    const pressed = clock(); // a preset means "from now": judged and sent from the moment of the press, not from when the dialog opened
    const until = preset === "custom" ? parseLocal(custom) : presetTime(preset, pressed);
    const untilOk = until !== null && inRange(until, pressed);
    setTooSoon(!untilOk);
    if (!untilOk || !reasonOk || until === null) {
      setTried(true);
      return;
    }
    park.mutate({ version: ticket.version, until: until.toISOString(), reason: clean }, { onSuccess: onClose });
  };
  const label = (p: ParkPreset) => t(`ticket.park.preset.${p}`);
  return (
    <dialog {...dialog} className="card-dialog" aria-labelledby={titleId} data-testid="park-dialog">
      <Card>
        <Card.Header title={t("ticket.park.dialogTitle", { key: ticket.key })} titleId={titleId} />
        <Card.Body>
          <form className="stack" noValidate onSubmit={(e) => { e.preventDefault(); submit(); }}>
            <p className="muted">{t("ticket.park.dialogText")}</p>
            <Field control="select" label={t("ticket.park.until")} value={preset} onChange={(e) => { setPreset(e.target.value as ParkPreset); setTooSoon(false); }} data-testid="park-until" error={tooSoon && preset !== "custom" ? t("ticket.park.refused.range") : undefined}>
              {[...presets, "custom" as const].map((p) => <option key={p} value={p}>{label(p)}</option>)}
            </Field>
            {preset === "custom" ? (
              <Field
                label={t("ticket.park.custom")}
                type="datetime-local"
                value={custom}
                onChange={(e) => { setCustom(e.target.value); setTooSoon(false); }}
                min={toLocalValue(new Date(now.getTime() + MIN_PARK_MS))}
                max={toLocalValue(new Date(now.getTime() + MAX_PARK_MS))}
                aria-required="true"
                data-testid="park-custom"
                error={tooSoon ? t("ticket.park.refused.range") : undefined}
                hint={t("ticket.park.customHint")}
              />
            ) : null}
            <Field
              control="textarea"
              label={t("ticket.park.reasonLabel")}
              hint={t("ticket.park.reasonHint", { n: clean.length, max: REASON_MAX })}
              value={reason}
              rows={3}
              maxLength={REASON_MAX * 2}
              aria-required="true"
              autoFocus
              data-testid="park-reason-input"
              error={clean.length > REASON_MAX ? t("ticket.park.refused.reasonLong", { n: clean.length, max: REASON_MAX }) : tried && !reasonOk ? t("ticket.park.refused.reason") : undefined}
              onChange={(e) => setReason(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); submit(); } }}
            />
            {park.isError ? <p className="hint" role="alert" data-testid="park-refused">{t(parkRefusalKey(park.error))}</p> : null}
            <div className="notice-actions">
              <Button type="button" onClick={onClose}>{t("common.cancel")}</Button>
              <Button type="submit" variant="primary" disabled={park.isPending} data-testid="park-confirm">{t("ticket.park.confirm")}</Button>
            </div>
          </form>
        </Card.Body>
      </Card>
    </dialog>
  );
}
