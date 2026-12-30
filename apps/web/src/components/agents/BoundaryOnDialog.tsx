/* CL-315: before the agent write boundary goes on, the owner sees which agents wrote in a project they are not a member of, and makes them members there. While it is on
   the same dialog shows what it refused (no `turnOn` then). On is bound to
   this list (its mark); when it changed the dialog fetches it again and says so. It stays open after "Make member". Every line and button starts with the fixed name of the agent: the shown name
   can be an agent's own words. Primitives only: the card dialog, Button. */
import { useEffect, useRef, useState, type ReactNode } from "react";
import { addAgentToProjectWrite, useAgentWrite } from "../../api/agents";
import { useBoundaryList } from "../../api/boundaryList";
import { ApiError } from "../../api/client";
import type { BoundaryListResponse, BoundaryListRow, GlobalFeatureResponse, PutGlobalFeatureRequest } from "../../api/types";
import { useT } from "../../i18n";
import { formatDay } from "../../lib/time";
import { Button } from "../primitives";
import { AgentDialog } from "./ActionDialog";

type Shown = NonNullable<PutGlobalFeatureRequest["list"]>;
type Who = Pick<BoundaryListRow, "agentId" | "agentName" | "projectSlug" | "projectName">;
interface Props {
  busy: boolean;
  held?: GlobalFeatureResponse["held"];
  turnOn?: (list: Shown, onError: (error: unknown) => void) => void;
  onClose: () => void;
}
// Literal keys (the i18n test reads them from the source).
const HELD = { roles: "agents.features.boundary.held.roles", unreadable: "agents.features.boundary.held.unreadable" } as const;
const WHY = { agent_off: "boundaryList.why.agentOff", agent_removed: "boundaryList.why.agentRemoved", project_archived: "boundaryList.why.projectArchived" } as const;

function Line({ row, children }: { row: BoundaryListRow; children?: ReactNode }) {
  const { t, lang } = useT();
  const parts = [
    row.comments ? t(row.comments === 1 ? "boundaryList.comment" : "boundaryList.comments", { n: row.comments }) : "",
    row.tickets ? t(row.tickets === 1 ? "boundaryList.ticket" : "boundaryList.tickets", { n: row.tickets }) : "",
    row.otherChanges ? t(row.otherChanges === 1 ? "boundaryList.other" : "boundaryList.others", { n: row.otherChanges }) : "",
  ].filter(Boolean);
  return (
    <div>
      <p>{t("boundaryList.in", { id: row.agentId, agent: row.agentName, project: row.projectName })}</p>
      <p className="hint">{t("boundaryList.counts", { what: parts.join(", "), day: formatDay(row.last, { lang }) })}{row.asLead ? ` ${t("boundaryList.asLead", { n: row.asLead })}` : null}</p>
      {children}
    </div>
  );
}

export function BoundaryOnDialog({ busy, held = null, turnOn, onClose }: Props) {
  const { t, lang } = useT();
  const list = useBoundaryList();
  const member = useAgentWrite();
  const [shown, setShown] = useState<BoundaryListResponse | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  const lines = useRef<HTMLDivElement>(null);
  const last = useRef<HTMLButtonElement>(null);
  const next = useRef<number | null>(null);
  const sentence = (e: unknown) => (e instanceof ApiError && e.status >= 400 && e.status < 500 ? e.message : t("boundaryList.failed"));
  const load = () => list.mutate(undefined, { onSuccess: setShown, onError: (e) => { setShown(null); setSaid(sentence(e)); } });
  // eslint-disable-next-line react-hooks/exhaustive-deps -- once when the dialog opens
  useEffect(load, []);
  const waits = busy || list.isPending || member.isPending;
  // The line of the button goes: the focus moves to the line that takes its place, or to the last one.
  useEffect(() => {
    if (next.current === null || waits) return;
    const buttons = lines.current?.querySelectorAll("button") ?? [];
    (buttons[Math.min(next.current, buttons.length - 1)] ?? last.current)?.focus();
    next.current = null;
  }, [shown, waits]);
  const add = (row: Who, button: HTMLButtonElement) => {
    next.current = [...(lines.current?.querySelectorAll("button") ?? [])].indexOf(button);
    setSaid(null);
    member.mutate(addAgentToProjectWrite(row.agentId, row.projectSlug), { onSuccess: load, onError: (e) => { setSaid(sentence(e)); load(); } });
  };
  const go = () => {
    if (!shown || !turnOn) return;
    setSaid(null);
    turnOn({ since: shown.since, mark: shown.mark }, (e) => { setSaid(sentence(e)); if (e instanceof ApiError && e.code === "stale") load(); });
  };
  const makeMember = (row: Who) => (
    <Button disabled={waits} aria-label={t("boundaryList.makeMemberOf", { id: row.agentId, agent: row.agentName, project: row.projectName })} onClick={(e) => add(row, e.currentTarget)}>{t("boundaryList.makeMember")}</Button>
  );
  const refused = shown?.refused;
  return (
    <AgentDialog title={t(turnOn ? "agents.features.boundary.confirmOnTitle" : "boundaryList.refused.dialog")} onClose={onClose}>
      <div className="stack" data-testid="boundary-on-dialog">
        {turnOn ? <p>{held ? t("agents.features.boundary.confirmHeld", { why: t(HELD[held]) }) : t("agents.features.boundary.confirmOn")}</p> : null}
        {said ? <p role="alert">{said}</p> : null}
        {list.isPending && !shown ? <p className="muted" role="status">{t("boundaryList.reading")}</p> : null}
        {shown ? (
          <div className="stack" ref={lines}>
            {refused ? (
              <section className="stack" data-testid="boundary-refused">
                <h3 className="help-group-title">{t("boundaryList.refused.title", { from: formatDay(refused.since, { lang }) })}</h3>
                {refused.complete ? null : <p role="alert">{t("boundaryList.refused.incomplete")}</p>}
                {held === "unreadable" ? <p role="status">{t("boundaryList.refused.unwritten")}</p> : null}
                {refused.rows.length === 0 ? (held === "unreadable" ? null : <p>{t("boundaryList.refused.none")}</p>) : (
                  <ul className="list">
                    {refused.rows.map((row) => (
                      <li key={`${row.agentId} ${row.projectSlug}`} className="row-split">
                        <div>
                          <p>{t("boundaryList.in", { id: row.agentId, agent: row.agentName, project: row.projectName })}</p>
                          <p className="hint">{t(row.refusals === 1 ? "boundaryList.refused.one" : "boundaryList.refused.many", { n: row.refusals, day: formatDay(row.last, { lang }) })}</p>
                        </div>
                        {row.canJoin ? makeMember(row) : null}
                      </li>
                    ))}
                  </ul>
                )}
                {refused.more ? <p>{t("boundaryList.refused.more", { n: refused.more })}</p> : null}
                <p>{t("boundaryList.refused.noRequest")}</p>
                <p className="hint">{t(held === "roles" ? "boundaryList.refused.know.roles" : "boundaryList.refused.know")}</p>
              </section>
            ) : null}
            <section className="stack" data-testid="boundary-list">
              <h3 className="help-group-title">{t("boundaryList.title", { from: formatDay(shown.since, { lang }), to: formatDay(shown.until, { lang }), days: shown.days })}</h3>
              {shown.rows.length === 0 ? <p>{t("boundaryList.nobody")}</p> : (
                <>
                  <p>{t(shown.rows.length === 1 ? "boundaryList.line" : "boundaryList.lines", { n: shown.rows.length })}</p>
                  <ul className="list">
                    {shown.rows.map((row) => (
                      <li key={`${row.agentId} ${row.projectSlug}`} className="row-split">
                        <Line row={row} />
                        {makeMember(row)}
                      </li>
                    ))}
                  </ul>
                  <p>{t("boundaryList.stays")}</p>
                </>
              )}
            </section>
            {shown.apart.length > 0 ? (
              <section className="stack" data-testid="boundary-list-apart">
                <h3 className="help-group-title">{t("boundaryList.apart")}</h3>
                <p>{t("boundaryList.apartHolds")}</p>
                <ul className="list">{shown.apart.map((row) => <li key={`${row.agentId} ${row.projectSlug}`} className="row-split"><Line row={row}><p className="hint">{t(WHY[row.why])}</p></Line></li>)}</ul>
              </section>
            ) : null}
            <section>
              <h3 className="help-group-title">{t("boundaryList.know")}</h3>
              <ul>
                <li>{t("boundaryList.know.now")}</li>
                <li>{t("boundaryList.know.allowed")}</li>
                <li>{t("boundaryList.know.other")}</li>
                <li>{t("boundaryList.know.not")}</li>
                <li>{t(held ? "boundaryList.know.owner.roles" : "boundaryList.know.owner")}</li>
              </ul>
            </section>
          </div>
        ) : null}
        <div className="notice-actions">
          {turnOn ? <Button ref={last} variant="danger" disabled={!shown || waits} onClick={go}>{t("boundaryList.turnOn")}</Button> : null}
          <Button ref={turnOn ? undefined : last} disabled={busy} onClick={onClose}>{t(turnOn ? "common.cancel" : "common.close")}</Button>
        </div>
      </div>
    </AgentDialog>
  );
}
