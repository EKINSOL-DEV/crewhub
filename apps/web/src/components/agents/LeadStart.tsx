/* CL-233 (CLI first): crewhub never starts an agent from the web. A lead that is gone is started on the machine with one command; the page only says
   which command. The probe's team snapshot is the one per-agent fact the API has about "is it running": a lead whose herdr agent is in a fresh snapshot
   runs; a lead that is not in a FRESH snapshot is not running; with no fresh snapshot nothing is known and nothing is claimed (the lead's page then
   shows the command under a neutral line). */
import { CommandOnly } from "../../mobile/flow";
import { useEffect, useState } from "react";
import type { AgentDetailOut } from "../../api/types";
import { useAgentsInventory } from "../../api/agents";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { SNAPSHOT_FRESH_MS } from "../team/blocked";
import { useTeam } from "../../api/team";
import { Button, Card, Field } from "../primitives";
import { useToast } from "../Toast";
import "./agents.css";
import { useConfirmedLeadStart, useLeadStartRequest, type LeadStartRequest } from "../../api/leadStarts";

/** The same freshness the Team page uses (the probe rewrites the snapshot's timestamp every 30 s). */
const FRESH_MS = SNAPSHOT_FRESH_MS;

export const leadStartCommand = (name: string) => `crewhub lead start ${name}`;

/** The agents (by id) the probe sees in herdr, or null when there is no fresh snapshot to say. */
export function useRunningAgents(): Set<string> | null {
  const team = useTeam().data;
  if (!team || team.ts === "" || Date.now() - Date.parse(team.ts) > FRESH_MS) return null;
  return new Set(team.sessions.flatMap((s) => s.agents.map((a) => a.name)));
}

/* An external bot (CL-314) has no lane: it is never "a lead that is not running" and has no command that starts it. */
export const isLead = (agent: AgentDetailOut) => agent.role === "lead" && !agent.disabled && !agent.isBuilderReader && !agent.external;

/** True / false when the probe can say, null when it cannot. */
export const runsInHerdr = (agent: AgentDetailOut, running: Set<string> | null): boolean | null =>
  running === null ? null : running.has(agent.id) || (agent.lane !== null && running.has(agent.lane.name));

/** The command as a copy field (the same Field variant the command lines elsewhere use). */
export function LeadStartField({ name, id }: { name: string; id: string }) {
  const { t } = useT();
  return <CommandOnly><Field control="code" id={id} label={t("agents.cli.command")} value={leadStartCommand(name)} /></CommandOnly>;
}

/* "Start the lead again" (CL-268 piece 5): the owner's start request for a lead that is gone. The machine's `crewhub host watch` answers it with ONE fixed word.
   `main` is the primary action of a lead the probe says is gone; `secondary` is the small button beside a lead that looks fine where no probe reports (a Mac):
   "use it if the lead is not running". A lead that IS running answers `name_taken` and nothing is started (proven by a test against the real app). Only the owner may ask (CL-477: the route is owner-only), after a confirmation: anyone else sees one plain line. A request nobody answered for 2 minutes names the terminal road. */
const UNANSWERED_MS = 120_000;
const RESULT_MS = 600_000; // an answer older than this is history, not news

export function useNow(everyMs: number) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), everyMs);
    return () => clearInterval(timer);
  }, [everyMs]);
  return now;
}

export type StartView = "none" | "waiting" | "unanswered" | "answered";
/** What the newest request means now: waiting (asked, under 2 minutes), unanswered (2 minutes or more, or `expired`), answered (a word, recent), or none. */
export function startView(request: LeadStartRequest | null | undefined, now: number): StartView {
  if (!request) return "none";
  if (request.state !== "answered") return now - Date.parse(request.requestedAt) > UNANSWERED_MS ? "unanswered" : "waiting";
  if (request.answer === "expired") return now - Date.parse(request.answeredAt ?? request.requestedAt) < RESULT_MS ? "unanswered" : "none"; // CL-733: counted from the expiry (a request expires 15 min or more after it was made)
  return request.answeredAt && now - Date.parse(request.answeredAt) < RESULT_MS ? "answered" : "none";
}

/** The owner's Yes before any lead start is asked (CL-477); the setup step, the settings page and the guided road all render this one. */
export function LeadStartConfirm({ words = "agents.leadStart", onYes, onNo }: { words?: string; onYes: () => void; onNo: () => void }) {
  const { t } = useT();
  return (
    <div data-testid="lead-start-confirm">
      <p>{t(`${words}.confirm`)}</p>
      <div className="notice-actions">
        <Button variant="primary" size="sm" onClick={onYes}>{t(`${words}.confirmYes`)}</Button>
        <Button size="sm" onClick={onNo}>{t(`${words}.confirmNo`)}</Button>
      </div>
    </div>
  );
}

/** `words` is the prefix of the lines it shows: the shared `agents.leadStart` (Settings > Agents, any project's lead), or the setup step's own `onboarding.assistant` ("your assistant"). */
export function LeadStartAgain({ name, variant, words = "agents.leadStart", size, withCommand }: { name: string; variant: "main" | "secondary"; words?: string; size?: "sm"; withCommand?: boolean }) {
  const { t } = useT();
  const { isOwner, isDesktop } = useSession();
  const { toastError } = useToast();
  const request = useLeadStartRequest(name).data;
  const ask = useConfirmedLeadStart(name);
  const now = useNow(5000);
  const view = startView(request, now);
  const waiting = view === "waiting" || ask.isPending;
  return (
    <div className="lead-start-again" data-testid="lead-start-again" data-variant={variant} data-view={view}>
      {isOwner ? (
        ask.confirming && !waiting ? (
          <LeadStartConfirm words={words} onYes={() => ask.confirm({ onError: toastError })} onNo={ask.cancel} />
        ) : (
          <div className="notice-actions">
            <Button variant={variant === "main" ? "primary" : "default"} size={size ?? (variant === "main" ? undefined : "sm")} aria-disabled={waiting || undefined} onClick={() => { if (!waiting) ask.request(); }}>
              {t(`${words}.button`)}
            </Button>
            {variant === "secondary" ? <span className="hint">{t(`${words}.ifStopped`)}</span> : null}
          </div>
        )
      ) : (
        <p className="hint" data-testid="lead-start-admin-only">{t(`${words}.adminOnly`)}</p>
      )}
      {view === "waiting" ? <p className="hint" role="status" data-testid="lead-start-waiting">{t(`${words}.waiting`)}</p> : null}
      {view === "answered" && request?.answer ? <p className="hint" role="status" data-testid="lead-start-answer" data-answer={request.answer}>{t(`${words}.answer.${request.answer}`)}</p> : null}
      {view === "unanswered" ? (
        <div data-testid="lead-start-unanswered">
          <p className="hint" role="status">{t(`${words}.unanswered`)}</p>
          {withCommand ? null : <LeadStartField name={name} id={`lead-start-again-${variant}`} />}
          <p className="hint">{t(isDesktop ? `${words}.terminalApp` : `${words}.terminal`)}</p>
        </div>
      ) : null}
      {/* CL-589: the command stays under the button as the fallback for a computer without the background service (shown once, always). */}
      {withCommand ? <LeadStartField name={name} id={`lead-start-command-${name}`} /> : null}
    </div>
  );
}

/** CL-589: the leads the probe does not see (a FRESH snapshot without them; no alarm otherwise), for an admin; the same predicate on Settings > Agents and the Dashboard. */
export function useNotRunningLeads(): AgentDetailOut[] {
  const { isAdmin } = useSession();
  const inventory = useAgentsInventory(isAdmin).data;
  const running = useRunningAgents();
  return inventory?.mode === "inventory" ? inventory.agents.filter((a) => isLead(a) && runsInHerdr(a, running) === false) : [];
}

/** CL-589: the notice "Leads that are not running": each lead with the owner's Start button (Confirm, request, answer) and the command under it. Primitives only (Card notice, Button). */
export function NotRunningLeads({ leads }: { leads: AgentDetailOut[] }) {
  const { t } = useT();
  if (!leads.length) return null;
  return (
    <Card variant="notice" state="attention" role="status" data-testid="leads-not-running">
      <Card.Body>
        <p className="notice-text"><span className="notice-title">{t("agents.gone.title")}</span><span className="notice-hint">{t("agents.gone.text")}</span></p>
        {leads.map((lead) => (
          <div key={lead.id} className="agent-gone">
            <span className="agent-gone-name">{lead.displayName}</span>
            <LeadStartAgain name={lead.id} variant="main" withCommand />
          </div>
        ))}
      </Card.Body>
    </Card>
  );
}
