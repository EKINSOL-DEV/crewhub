/* CL-530 part 2: "Make a new lead and start it on this computer" in the New project wizard of a SERVER install. Three parts, only primitives (Field, Button, Chip, Card):
   `WebLeadBlock` (step 2: the lead's name, its herdr session on this computer, model, effort and account), `WebLeadPlan` (step 3: the server's plan card, its problems in
   words; the click is the owner's confirmation) and `WebLeadDone` (what the start says: Starting..., Running, or why not; a repo project waits for its clone, with Clone
   now). CL-768: crewhub works with one computer, so there is no computer to choose: the body still names this computer's id, as the API asks. Nothing here holds a key
   or starts a program: this computer's host watch does, after the click. */
import { useEffect, useMemo, useState } from "react";
import { useTools } from "../../../api/tools";
import { canStartLeads, thisComputer } from "../../tools/computersModel";
import { useModels } from "../../../api/models";
import { useClaudeAccounts, type ServerLeadPlan } from "../../../api/serverLead";
import type { AgentOut } from "../../../api/types";
import { useT } from "../../../i18n";
import { useLeadStartRequest } from "../../../api/leadStarts";
import { LeadStartField, startView, useNow } from "../../agents/LeadStart";
import { useSession } from "../../../state/session";
import { Card, Chip, Field } from "../../primitives";
import { Icon } from "../../Icon";
import { defaultName, nameProblem } from "./leadFields";
import { ModelChoiceFields } from "./ModelChoiceFields";
import { RoleField, useRolesFor } from "./RoleField";
import { useModelChoice } from "./useModelChoice";
import type { AgentProfileOut } from "../../../api/types";
import { StartStatus } from "./StartStatus";

/** What the person chose; `null` while something is missing or wrong. */
export interface WebLeadChoice { leadName: string; session: string; model: string; effort: string; accountId: number }

export function WebLeadBlock({ slug, agents, onChange }: { slug: string; agents: AgentOut[]; onChange: (choice: WebLeadChoice | null) => void }) {
  const { t } = useT();
  const [existing] = useState(() => new Set(agents.map((a) => a.id)));
  const [name, setName] = useState<string | null>(null);
  const [sessionPick, setSession] = useState<string | null>(null);
  const [accountPick, setAccount] = useState<number | null>(null);
  const [role, setRole] = useState<AgentProfileOut | null>(null); // CL-605 (R1): always starts on "No role"
  const here = thisComputer(useTools(true).data).host;
  const host = here !== null && canStartLeads(here) ? here : null;
  const running = (host?.herdr?.sessions ?? []).filter((s) => s.running).map((s) => s.name);
  const session = sessionPick ?? (running.length === 1 ? running[0] : ""); // exactly ONE running session: it is the default; several: the person chooses
  const models = useModels(true);
  /* CL-665 (PR 4): the same rules as "Start my assistant" (the hook): a listed model without an effort list = medium, an empty model id is wrong, "Another model" always offered, no model list = "Another model". This form starts claude only. While the list is UNKNOWN (`models === null`: loading or failed) the hook's `efforts` narrowing gives `null`: no effort chooser and `medium` is sent, as before (a person could otherwise pick an effort the server does not offer for the model they type). */
  /* CL-605 (R2): a role fills in its model and effort, which stay editable; the plan request carries the FILLED model and effort (no lead here to read a role), so the server needs no new field. */
  const picked = useModelChoice({ models, programs: ["claude"], noEffort: "medium", efforts: (listed) => (models === null ? null : listed), start: role ? { model: role.model, effort: role.effort ?? undefined } : undefined });
  const { modelId: model, effort, otherModel, modelBad, clearPicks } = picked;
  const roles = useRolesFor("claude");
  const accounts = useClaudeAccounts(true).data ?? [];
  const accountId = accountPick ?? accounts[0]?.id ?? 1;
  const leadName = name ?? defaultName(slug);
  const nameBad = nameProblem(leadName, existing);
  const choice = useMemo<WebLeadChoice | null>(
    () => (host && nameBad === null && !modelBad && session !== "" ? { leadName, session, model, effort, accountId } : null),
    [host, nameBad, modelBad, session, leadName, model, effort, accountId],
  );
  useEffect(() => { onChange(choice); }, [choice]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="wizard-group" id="web-lead" data-testid="web-lead">
      <Field label={t("wizard.web.name")} id="w-name" autoComplete="off" spellCheck={false} maxLength={32} value={leadName} onChange={(e) => setName(e.target.value)} hint={t("wizard.web.name.hint")} error={nameBad === "taken" ? t("wizard.web.name.taken") : nameBad ? t("newlead.name.bad") : undefined} />
      {host === null ? <p className="hint" role="status">{t("wizard.web.noComputer")}</p> : null}
      {running.length === 0 ? (
        <Field label={t("wizard.web.session")} id="w-session" autoComplete="off" spellCheck={false} maxLength={63} value={session} onChange={(e) => setSession(e.target.value.trim())} hint={t("wizard.web.session.none")} />
      ) : (
        <Field control="select" label={t("wizard.web.session")} id="w-session" value={session} onChange={(e) => setSession(e.target.value)} hint={running.length === 1 ? t("wizard.web.session.one") : t("wizard.web.session.many")}>
          {running.length > 1 ? <option value="">{t("wizard.web.session.choose")}</option> : null}
          {running.map((s) => <option key={s} value={s}>{s}</option>)}
        </Field>
      )}
      <RoleField id="w-role" roles={roles} value={role} onPick={(r) => { setRole(r); clearPicks(); }} />
      <ModelChoiceFields choice={picked} layout="row" ids={{ model: "w-model", effort: "w-effort", other: "w-model-other" }} modelText={(m) => m.label || m.model}
        labels={{ model: t("wizard.web.model"), otherModel: t("newlead.model.other"), effort: t("wizard.web.effort"), modelId: t("newlead.model.otherLabel") }}
        idError={modelBad && otherModel.trim() !== "" ? t("newlead.model.bad") : undefined} />
      {accounts.length > 1 ? (
        <Field control="select" label={t("wizard.web.account")} id="w-account" value={String(accountId)} onChange={(e) => setAccount(Number(e.target.value))} hint={t("wizard.web.account.hint")}>
          {accounts.map((a) => <option key={a.id} value={a.id}>{a.label}</option>)}
        </Field>
      ) : null}
    </div>
  );
}

/** The server's plan card: its problems in words (nothing is written until the click). `null` plan = still asking. */
/** `sentence`: the server's own words when it refused the effort (`startRefusal`), else the form's general line. */
export function WebLeadPlan({ plan, error, sentence = null }: { plan: ServerLeadPlan | null; error: boolean; sentence?: string | null }) {
  const { t } = useT();
  if (error) return <p className="hint" role="alert" data-testid="web-lead-plan-error">{sentence ?? t("wizard.web.plan.error")}</p>;
  if (plan === null) return <p className="hint" role="status">{t("wizard.web.plan.asking")}</p>;
  if (plan.problems.length === 0) return <Chip.Check state="ok">{t("wizard.web.plan.ok")}</Chip.Check>;
  return (
    <Card variant="notice" state="attention" role="alert" data-testid="web-lead-problems">
      <Card.Body>
        {plan.problems.map((p) => <p key={p} className="notice-text"><span className="notice-title"><Icon name="alert" size="sm" />{t(`wizard.web.problem.${p}`)}</span></p>)}
      </Card.Body>
    </Card>
  );
}

/** After the click: Starting..., Running or why not (the start request's fixed answer words); a repo project waits for its clone, with Clone now. */
export function WebLeadDone({ lead, slug, repo }: { lead: string; slug: string; repo: boolean }) {
  const { t } = useT();
  const { isDesktop } = useSession();
  const request = useLeadStartRequest(lead).data;
  const now = useNow(5000);
  const answered = request?.state === "answered" && request.answer !== null;
  /* CL-731: a request nobody took for two minutes says so, as the Dashboard card does (`startView`); a request held for its clone is waiting on purpose. */
  const unanswered = !answered && request?.held !== "clone" && startView(request, now) === "unanswered";
  const line = request?.held === "clone" ? t("wizard.web.held") : answered ? t(`agents.leadStart.answer.${request.answer}`) : unanswered ? t("agents.leadStart.unanswered") : t("agents.leadStart.waiting");
  return (
    <div className="wizard-group" data-testid="web-lead-done">
      <span className="label">{t("wizard.web.done.lead", { lead })}</span>
      <div className="chip-row">
        {answered ? <Chip.Check state={request.answer === "ok" ? "ok" : "missing"}>{request.answer === "ok" ? t("wizard.web.running") : t("wizard.web.notStarted")}</Chip.Check> : unanswered ? <Chip.Check state="missing">{t("wizard.web.notStarted")}</Chip.Check> : <Chip.Check state="unknown">{request?.held === "clone" ? t("wizard.web.waitingClone") : t("wizard.web.starting")}</Chip.Check>}
      </div>
      <p className="hint" role="status">{line}</p>
      {unanswered ? <div data-testid="web-lead-unanswered"><LeadStartField name={lead} id={`web-lead-command-${lead}`} /><p className="hint">{t(isDesktop ? "agents.leadStart.terminalApp" : "agents.leadStart.terminal")}</p></div> : null}
      {repo ? <StartStatus slug={slug} /> : null}
    </div>
  );
}
