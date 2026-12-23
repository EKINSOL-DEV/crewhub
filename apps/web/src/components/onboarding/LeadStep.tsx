/* The wizard's lead step (CL-43 O6c, rewritten for CL-233 CLI first): the crewhub lead is started on the machine with one command, never from the web.
   The server decides every state (`step.facts.missing`), this file only shows them:
     tools not ready      -> says so, links to the environment step
     not the owner        -> "Waiting for the owner"
     never started        -> the command for THIS install (`crewhub setup --session <s>`, the session of the lead's row) as a copy field
     gone                 -> (CL-268 piece 5) it ran (its key was used), a probe reports, it is not in the fresh snapshot and was not seen for 3 minutes:
                             "Start the lead again" as the main action, answered by the background service on the machine
     running / starting   -> "Open dispatch" (what it does, said plainly); while no team status exists a toggle "No team status yet?" with `crewhub service status` and a "Go on anyway" button (the owner's word); where no probe
                             ever reported (a Mac) a small "Start the lead again" beside it; one line that the postman runs in the same space, when it does
   The frame owns Back, Skip and Continue. */
import { useState } from "react";
import { ApiError, failureKey, nameKeyLikeRefusal } from "../../api/client";
import { useSetupLead, useSetupStatus } from "../../api/setup";
import { useOnboarding, useOpenDispatch } from "../../api/onboarding";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Icon } from "../Icon";
import { LeadStartAgain } from "../agents/LeadStart";
import { AssistantDesktop } from "./AssistantDesktop";
import { POSTMAN, useBlockedSentence } from "../team/blocked";
import { sessionOf, sessionProblem, SessionPicker, useRunningSessions, type SessionValue } from "../placement/Pickers";
import { Button, Card, Field } from "../primitives";
import { AGENT_NAME } from "../../api/types";
import { leadStepShows, seenRecently, useLeadFacts } from "./leadFacts";
import { CommandOnly, CommandsOnComputer, ComputerOnly } from "../../mobile/flow";
import { useOwnActionVariant } from "./ownAction";
import type { StepBodyProps } from "./steps";

export const STATUS_COMMAND = "crewhub service status"; // read-only: shows the service, its two watch jobs and, since CL-736, one `team probe:` line (ran well, never ran yet, running now, FAILED, not installed, not loaded or unknown; never red)
export const ASSISTANT_FOLDER = "~/crewhub-assistant"; // CL-346: the dedicated folder the desktop app suggests (never the home folder: the program must trust the folder it works in)
export const TRUST_COMMAND = `cd ${ASSISTANT_FOLDER} && claude`; // the folder is made by `crewhub setup` itself (CL-349); only the person gives the trust
export const SETUP_COMMAND = "crewhub setup"; // no flag: the command reads the session the owner chose from the lead row (CL-303)


/** The "tools are not ready" notice's one action: the filled button while Continue is quiet (CL-610.11), else a plain one. */
function GoToComputer() {
  const { t } = useT();
  const own = useOwnActionVariant();
  return <Button variant={own} size="sm" to="?step=tools">{t("onboarding.lead.tools.go")}</Button>;
}

export function LeadStep({ step }: StepBodyProps) {
  const { t } = useT();
  const { isOwner, isDesktop } = useSession();
  const onboarding = useOnboarding(true);
  const toolsReady = onboarding.data?.steps.find((s) => s.step === "tools")?.facts.ready ?? false;
  const missing = step.facts.missing;
  const ready = step.facts.ready;
  const facts = useLeadFacts();
  /* Started = its own key was used (the server's `lead_not_started` and the two key facts are absent). Gone = it started, a probe reports, the fresh snapshot
     lacks it (`no_snapshot`), and it was not seen for 3 minutes (a lead just started has not yet had time to show in the snapshot). */
  const started = !missing.some((m) => m === "no_inbox_lead" || m === "no_lead_key" || m === "lead_not_started");
  const snapshotMissing = missing.includes("no_snapshot");
  const gone = started && snapshotMissing && !seenRecently(facts.lead?.lastSeenAt);
  /* CL-303: a fresh installation has no lead until the owner names it (`leadChosen` false): the first thing here is its name and its herdr session. */
  const naming = useSetupStatus().data?.leadChosen === false;
  const view = ready ? "ready" : !isOwner ? "owner" : naming ? "name" : !started ? (!toolsReady ? "tools" : "command") : gone ? "gone" : "running";
  const shows = leadStepShows({ started, ready, missing, snapshotMissing, isDesktop, gone: view === "gone" });
  const leadName = facts.lead?.id ?? "";
  /* CL-285 C: a fresh team snapshot says the lead's pane (or the postman's) waits on a question of its own: the same sentence as everywhere, nothing is pressed for it. */
  const blockedSentence = useBlockedSentence();
  const stuck = [blockedSentence(leadName) ?? blockedSentence(facts.lead?.lane?.name ?? ""), blockedSentence(POSTMAN, "postman")].filter((s): s is string => s !== null);
  const sessions = useRunningSessions(isOwner && view === "name");
  const runs = (view === "ready" || view === "running") && !snapshotMissing; // the lead is up (not merely just started)
  return (
    <div className="wizard-group" data-testid="step-body-lead" data-state={view}>
      <p className="wizard-lead">{t("onboarding.lead.text")}</p>
      {!started ? <p className="hint">{t("onboarding.lead.optional")}</p> : null}
      {runs ? (
        <ul className="checklist-items" data-testid="lead-ready">
          <li data-state="done"><Icon name="check" /><span><span className="sr-only">{t("wizard.sr.done")}</span>{view === "ready" ? t("onboarding.lead.ready") : t("onboarding.lead.running")}</span></li>
          {facts.postmanInSameSpace ? <li data-state="done" data-testid="lead-postman"><Icon name="check" /><span><span className="sr-only">{t("wizard.sr.done")}</span>{t("onboarding.lead.postman")}</span></li> : null}
        </ul>
      ) : null}
      {stuck.length > 0 ? (
        <Card variant="notice" role="status" data-testid="lead-blocked">
          <Card.Body>
            {stuck.map((s) => <p className="notice-text" key={s}><span className="notice-title"><Icon name="alert" size="sm" />{s}</span></p>)}
          </Card.Body>
        </Card>
      ) : null}
      {runs && facts.noProbe === true && leadName !== "" ? (
        <ComputerOnly><div data-testid="lead-start-secondary"><LeadStartAgain name={leadName} variant="secondary" words="onboarding.assistant" /></div></ComputerOnly>
      ) : null}
      {view === "gone" && leadName !== "" ? (
        <Card variant="notice" role="status" data-testid="lead-gone">
          <Card.Body>
            <p className="notice-text"><span className="notice-title"><Icon name="alert" size="sm" />{t("onboarding.lead.gone.title")}</span><span className="notice-hint">{t("onboarding.lead.gone.text", { name: leadName })}</span></p>
            <ComputerOnly><LeadStartAgain name={leadName} variant="main" words="onboarding.assistant" /></ComputerOnly>
            <CommandsOnComputer />
          </Card.Body>
        </Card>
      ) : null}
      {view === "tools" ? (
        <Card variant="notice" role="status" data-testid="lead-tools">
          <Card.Body>
            <p className="notice-text"><span className="notice-title"><Icon name="ring" size="sm" />{t("onboarding.lead.tools.title")}</span><span className="notice-hint">{t("onboarding.lead.tools.text")}</span></p>
            <div className="notice-actions"><GoToComputer /></div>
          </Card.Body>
        </Card>
      ) : null}
      {view === "name" ? <NameLead sessions={sessions} /> : null}
      {view === "owner" ? <p className="hint" role="status" data-testid="lead-owner-only">{t("onboarding.lead.owner")}</p> : null}
      {view === "command" ? (
        <Card variant="notice" role="status" data-testid="lead-command">
          <Card.Body>
            {/* the desktop app starts the assistant itself (AssistantDesktop says so): the "never from the web" lines are the server's */}
            {isDesktop ? null : <p className="notice-text"><span className="notice-title"><Icon name="terminal" size="sm" />{t("onboarding.lead.cli.title")}</span><span className="notice-hint">{t("onboarding.lead.cli.text")}</span></p>}
            {isDesktop ? (
              <div className="wizard-group" data-testid="lead-folder">
                <p className="notice-text"><span className="notice-title"><Icon name="folder" size="sm" />{t("onboarding.lead.folder.title")}</span><span className="notice-hint">{t("onboarding.lead.folder.text")}</span></p>
                <ComputerOnly><AssistantDesktop setupCommand={SETUP_COMMAND} trustCommand={TRUST_COMMAND} /></ComputerOnly>
              </div>
            ) : null}
            {isDesktop ? null : <CommandOnly><Field control="code" id="lead-setup-command" label={isDesktop ? t("onboarding.lead.folder.step1") : t("onboarding.lead.command")} value={SETUP_COMMAND} hint={shows.commandLineKey ? `${t("onboarding.lead.cli.hint")} ${t(shows.commandLineKey)}` : t("onboarding.lead.cli.hint")} /></CommandOnly>}
            <CommandsOnComputer />
            {/* what is missing is said ONCE, in the frame's "Not ready" box (CL-334): not here, not under the running card */}
          </Card.Body>
        </Card>
      ) : null}
      {/* the "is running" card only when the assistant really answered (its own key was used): before that only the command card (CL-334) */}
      {shows.runningCard ? <><ComputerOnly><Dispatch missing={missing} /></ComputerOnly><CommandsOnComputer /></> : null}
    </div>
  );
}

/* CL-303: a fresh installation has no assistant until the owner names it and chooses the herdr session it will live in. Two fields and one button, nothing else
   (the same Field, SessionPicker and Button as everywhere); the server finishes the setup in one step and the command below then needs no flag. */
function NameLead({ sessions }: { sessions: string[] | null }) {
  const { t } = useT();
  const save = useSetupLead();
  const [name, setName] = useState("");
  const [picked, setPicked] = useState<SessionValue>({ pick: "default", name: "default" });
  const session = sessionOf(picked, sessions);
  const nameBad = name !== "" && !AGENT_NAME.test(name);
  const sessionBad = sessionProblem(picked, sessions);
  const ready = name !== "" && !nameBad && session !== "" && !sessionBad;
  const refused = save.error instanceof ApiError ? save.error : null;
  const field = (refused?.detail as { field?: string } | null)?.field;
  const nameError = nameBad ? t("onboarding.lead.name.bad") : refused && field === "name" ? (nameKeyLikeRefusal(refused) ?? t(refused.code === "conflict" ? "onboarding.lead.name.taken" : "onboarding.lead.name.bad")) : undefined;
  const go = () => {
    if (ready && !save.isPending) save.mutate({ name, session });
  };
  /* Not a <form>: the wizard frame is one (its Enter and its Continue belong to the frame). Enter in a field here names the assistant instead. */
  return (
    <div
      className="wizard-group"
      data-testid="lead-name"
      onKeyDown={(e) => {
        if (e.key === "Enter" && e.target instanceof HTMLInputElement) {
          e.preventDefault();
          go();
        }
      }}
    >
      <p className="notice-text"><span className="notice-title"><Icon name="bot" size="sm" />{t("onboarding.lead.name.title")}</span><span className="notice-hint">{t("onboarding.lead.name.text")}</span></p>
      <Field id="lead-name-input" label={t("onboarding.lead.name.label")} value={name} maxLength={32} autoComplete="off" autoCapitalize="none" spellCheck={false} onChange={(e) => setName(e.target.value.toLowerCase())} hint={t("onboarding.lead.name.hint")} error={nameError} />
      <SessionPicker id="lead-name-session" label={t("onboarding.lead.name.session")} hint={t("onboarding.lead.name.sessionHint")} value={picked} onChange={setPicked} sessions={sessions} withDefault />
      {save.error && field !== "name" ? <p className="hint" role="alert">{t(refused?.code === "conflict" ? "onboarding.lead.name.done" : failureKey(save.error, "onboarding.lead.name.failed"))}</p> : null}
      <div className="notice-actions"><Button variant="primary" aria-disabled={!ready || save.isPending || undefined} onClick={go}>{t("onboarding.lead.name.save")}</Button></div>
    </div>
  );
}

/* The lead is up and verified: dispatch is the one switch left. Opening it is the owner's word, said plainly. */
function Dispatch({ missing }: { missing: string[] }) {
  const { t } = useT();
  const open = useOpenDispatch();
  const [refused, setRefused] = useState<string[] | null>(null);
  const [manual, setManual] = useState(false); // the owner opened "No team status yet?"
  const waiting = missing.includes("no_snapshot");
  const others = missing.filter((m) => m !== "dispatch_gated" && m !== "no_snapshot");
  const gated = missing.includes("dispatch_gated");
  if (!gated && !waiting) return null;
  const go = (unitsConfirmed: boolean) => {
    if (open.isPending || others.length > 0 || (waiting && !unitsConfirmed)) return;
    setRefused(null);
    open.mutate(unitsConfirmed, {
      onError: (e) => {
        const codes = e instanceof ApiError && e.code === "step_not_ready" ? (e.detail as { missing?: unknown } | null)?.missing : null;
        setRefused(Array.isArray(codes) ? codes.filter((c): c is string => typeof c === "string") : []);
      },
    });
  };
  const blocked = others.length > 0;
  return (
    <div className="wizard-group" data-testid="lead-dispatch">
      <Card variant="notice" role="status">
        <Card.Body>
          <p className="notice-text"><span className="notice-title"><Icon name="ring" size="sm" />{t("onboarding.lead.dispatch.title")}</span><span className="notice-hint">{t("onboarding.lead.dispatch.text")}</span></p>
          {waiting ? (
            <>
              <p className="hint" data-testid="lead-snapshot">{t("onboarding.lead.snapshot")}</p>
              <div><Button size="sm" variant="ghost" expanded={manual} onClick={() => setManual(!manual)}>{t("onboarding.lead.units.toggle")}</Button></div>
              {manual ? (
                <>
                  <p className="hint">{t("onboarding.lead.units.text")}</p>
                  <CommandOnly><Field control="code" id="lead-status-command" label={t("onboarding.lead.units.label")} value={STATUS_COMMAND} /></CommandOnly>
                  <CommandsOnComputer />
                  <div className="notice-actions"><Button size="sm" aria-disabled={open.isPending || blocked || undefined} onClick={() => go(true)}>{t("onboarding.lead.units.confirm")}</Button></div>
                  <p className="hint">{t("onboarding.lead.units.confirmHint")}</p>
                </>
              ) : null}
            </>
          ) : (
            <div className="notice-actions"><Button variant="primary" size="sm" aria-disabled={open.isPending || blocked || undefined} onClick={() => go(false)}>{t("onboarding.lead.dispatch.open")}</Button></div>
          )}
          {refused ? (
            <p className="hint" role="alert" data-testid="lead-dispatch-refused">{refused.length > 0 ? refused.map((c) => t(`onboarding.missing.${c}`)).join(" ") : t("onboarding.lead.refused")}</p>
          ) : null}
        </Card.Body>
      </Card>
    </div>
  );
}
