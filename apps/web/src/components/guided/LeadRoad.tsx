/* CL-419 slice 2: steps 4 and 5 of the guided road (desktop app): the first project and its lead from the owner's OWN click (CL-421: no Confirm card, the click is the decision), the app
   following the start in sentences, the trust of the lead's folder, the recovery cards, and the first task. What the person decides is on the card and bound to its digest; the server makes the
   project, the lead, its lane and one start request in one transaction, and the machine makes the key and the pane (the server never holds a key). Fixed words in, one sentence each out.
   Primitives only (Card, Button, Chip, Field). */
import { useEffect, useState } from "react";
import { refusalText, startRefusal, useStartAssistant, type AssistantOut, type StartRefusal } from "../../api/desktopAssistant";
import { useCreateLead, useLeadPlan, type LeadFieldsBody, type LeadProblem } from "../../api/desktopLead";
import { useAgents } from "../../api/agents";
import { useT } from "../../i18n";
import { useCreateTicket } from "../../api/tickets";
import { failureKey, typedTextRefusal } from "../../api/client";
import { LeadStartConfirm } from "../agents/LeadStart";
import { useConfirmedLeadStart, useLeadStartRequest, type LeadStartAnswerWord } from "../../api/leadStarts";
import { Icon } from "../Icon";
import { useToast } from "../Toast";
import { AGENT_NAME } from "../../api/types";
import { useTypeDrafts } from "../../api/automations";
import { useProjectTypes } from "../../api/projectTypes";
import { usualPlace } from "../settings/projects/folders";
import { slugFromName } from "../settings/projects/wizard";
import { Button, Card, Field } from "../primitives";
import { CommandsOnComputer, ComputerOnly } from "../../mobile/flow";
import { TrustStepCard } from "./AssistantRoad";
import { writeRoad, type RoadState } from "./roadStore";

const DEFAULT_CHOICE = { kind: "claude", model: "opus", effort: "medium" };
/** The project's key, proposed from its name: up to three letters or digits, capitals (the person may change it when it is taken). */
export const keyFromName = (name: string) => slugFromName(name).replace(/[^a-z0-9]/g, "").toUpperCase().slice(0, 3);
export const leadNameOf = (name: string) => slugFromName(name).slice(0, 32).replace(/-+$/, "");

export function ProjectCard({ road, assistant, onMade }: { road: RoadState; assistant: AssistantOut | undefined; onMade: () => void }) {
  const { t } = useT();
  const [name, setName] = useState("demo");
  const [typePick, setType] = useState("");
  const [folderPick, setFolder] = useState<string | null>(null);
  const [changing, setChanging] = useState(false);
  const [keyPick, setKey] = useState<string | null>(null);
  const [problems, setProblems] = useState<LeadProblem[]>([]);
  const [refused, setRefused] = useState<StartRefusal | null>(null);
  const types = useProjectTypes();
  const [useRules, setUseRules] = useState(false); // CL-437b: "Use the <type> rule template?", default no
  const home = useAgents().data?.agentHome ?? null;
  const plan = useLeadPlan();
  const create = useCreateLead();
  const slug = slugFromName(name);
  const lead = leadNameOf(name);
  const key = keyPick ?? keyFromName(name);
  const choice = road.choice ?? DEFAULT_CHOICE;
  const folder = folderPick ?? (home ? usualPlace(home, slug) : "");
  const type = typePick || types[0]?.id || "";
  const typeDrafts = useTypeDrafts(type);
  const askRules = typeDrafts.length > 0; // no question for a type without drafts
  const typeLabel = types.find((x) => x.id === type)?.label ?? type;
  const session = assistant?.plan?.session ?? "";
  const assistantName = assistant?.plan?.name ?? "";
  const busy = plan.isPending || create.isPending;
  const bad = name.trim() === "" || slug === "" || !AGENT_NAME.test(lead) || !/^[A-Z][A-Z0-9]{1,7}$/.test(key) || folder === "" || session === "";
  const showKey = keyPick !== null || problems.some((p) => p === "key_taken" || p === "key_reserved");

  async function make() {
    if (bad || busy) return;
    setRefused(null);
    setProblems([]);
    const fields: LeadFieldsBody = {
      projectName: name.trim(), projectKey: key, projectSlug: slug, projectType: type || null, rootFolder: folder, leadName: lead,
      kind: choice.kind, model: choice.model, effort: choice.effort, folder, session, where: "split", ...(askRules && useRules ? { installDrafts: true } : {}),
    };
    try {
      const card = await plan.mutateAsync(fields);
      if (card.problems.length > 0) return void setProblems(card.problems);
      const made = await create.mutateAsync({ ...card.fields, planDigest: card.digest });
      writeRoad({ stage: "making", lead: { slug: made.projectSlug, key: made.projectKey, name: made.lead, project: name.trim(), ...(made.drafts ? { drafts: { created: made.drafts.created.length, skipped: made.drafts.skipped } } : {}) } });
      onMade();
    } catch (error) {
      const refusal = startRefusal(error);
      setRefused("sentence" in refusal ? refusal : { word: refusal.word === "stale" || refusal.word.startsWith("fault_") ? refusal.word : "failed" });
    }
  }
  return (
    <Card as="section" feature className="guided-card" aria-labelledby="guided-h" data-testid="guided-project">
      <Card.Body>
        <p className="eyebrow">{t("guided.lead.eyebrow")}</p>
        <h1 id="guided-h">{t("guided.lead.title")}</h1>
        <p className="guided-lead muted">{t("guided.lead.lead")}</p>
        <div className="guided-choice">
          <Field id="guided-pname" label={t("guided.lead.name")} value={name} maxLength={80} autoComplete="off" spellCheck={false} disabled={busy} onChange={(e) => { setName(e.target.value); setFolder(null); }} />
          {types.length > 0 ? (
            <Field control="select" id="guided-ptype" label={t("guided.lead.type")} value={type} disabled={busy} onChange={(e) => setType(e.target.value)}>
              {types.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
            </Field>
          ) : null}
        </div>
        {askRules ? (
          <div className="field-row" data-testid="guided-rule-template">
            <Field control="checkbox" id="guided-prules" label={t("guided.lead.rules.question", { type: typeLabel })} checked={useRules} disabled={busy} onChange={(e) => setUseRules(e.target.checked)} hint={t("guided.lead.rules.hint", { count: typeDrafts.length })} />
            <Card className="block" aria-label={t("guided.lead.rules.list", { type: typeLabel })}>
              <Card.Body>
                <ul className="list">{typeDrafts.map((d) => <li key={d.name}>{d.name}</li>)}</ul>
              </Card.Body>
            </Card>
          </div>
        ) : null}
        {changing || home === null ? (
          <Field id="guided-pfolder" label={t("guided.lead.folder")} value={folder} maxLength={255} autoComplete="off" spellCheck={false} hint={t("guided.lead.folderHint")} disabled={busy} onChange={(e) => setFolder(e.target.value)} />
        ) : (
          <div className="field-row">
            <span className="label">{t("guided.lead.folder")}</span>
            <div className="guided-facts"><code className="mono" data-testid="guided-folder">{folder.replace(home, "~")}</code><Button size="sm" onClick={() => setChanging(true)}>{t("guided.lead.folderChange")}</Button></div>
            <span className="hint">{t("guided.lead.folderHint")}</span>
          </div>
        )}
        {showKey ? <Field id="guided-pkey" label={t("guided.lead.key")} value={key} maxLength={8} autoComplete="off" spellCheck={false} hint={t("guided.lead.keyHint", { key })} disabled={busy} onChange={(e) => setKey(e.target.value.toUpperCase())} /> : null}
        <p className="hint">{t("guided.lead.who", { lead, program: choice.kind, model: choice.model, assistant: assistantName })}</p>
        {problems.length > 0 ? <div role="alert" data-testid="guided-problems">{problems.map((p) => <p className="hint" key={p}>{t(`guided.lead.problem.${p}`, { lead, key })}</p>)}</div> : null}
        {refused ? <p className="hint" role="alert" data-testid="guided-lead-refused">{refusalText(refused, "guided.lead.refused", t)}</p> : null}
        <ComputerOnly><div className="cluster guided-actions">
          <Button variant="primary" aria-disabled={bad || busy || undefined} disabled={busy} onClick={() => void make()} data-testid="guided-make-lead">{t("guided.lead.make")}</Button>
        </div></ComputerOnly>
        <CommandsOnComputer />
        <p className="hint">{t("guided.lead.decision", { lead })}</p>
      </Card.Body>
    </Card>
  );
}

const STOPPING: readonly LeadStartAnswerWord[] = ["no_session", "start_unproven", "pane_busy", "no_lane", "expired"];

/** The start of the lead as sentences. The machine's one fixed word decides which card: running (done), the trust step, a recovery card with ONE button, or the plain "did not start". */
export function MakingCard({ road, assistant, onRunning }: { road: RoadState; assistant: AssistantOut | undefined; onRunning: () => void }) {
  const { t } = useT();
  const lead = road.lead;
  const name = lead?.name ?? "";
  const request = useLeadStartRequest(name).data ?? null;
  const ask = useConfirmedLeadStart(name);
  const { toastError } = useToast(); // CL-731: a refused start says why (it was silent here), as on the Dashboard card
  const setup = useStartAssistant();
  const [rechecked, setRechecked] = useState(false);
  const answer = request?.state === "answered" ? request.answer : null;
  const assistantName = assistant?.plan?.name ?? "";
  useEffect(() => { if (answer === "ok") onRunning(); }, [answer, onRunning]);
  if (!lead) return null;
  if (ask.confirming)
    return <Card as="section" feature className="guided-card" aria-labelledby="guided-h" data-testid="guided-confirm"><Card.Body><h1 id="guided-h">{t("guided.making.title", { lead: name })}</h1><LeadStartConfirm onYes={() => { setRechecked(true); ask.confirm({ onError: toastError }); }} onNo={ask.cancel} /></Card.Body></Card>;
  if (answer === "folder_untrusted")
    return <TrustStepCard name={name} onRecheck={ask.request} checking={ask.isPending} still={rechecked && !ask.isPending} />;
  const stopped = answer !== null && answer !== "ok";
  const rows = [
    { key: "clicked", state: "done" },
    { key: "made", state: "done" },
    { key: "starting", state: answer === "ok" ? "done" : stopped ? "stopped" : "now" },
    { key: "trust", state: answer === "ok" ? "done" : "todo" },
    { key: "runs", state: answer === "ok" ? "done" : "todo" },
  ];
  const known = (STOPPING as readonly string[]).includes(answer ?? "");
  const again = ask.request;
  function openSession() {
    const plan = assistant?.plan;
    const choice = road.choice;
    if (!plan || !choice) return again();
    setup.mutate({ kind: choice.kind, model: choice.model, effort: choice.effort, planDigest: plan.digest }, { onSettled: ask.request });
  }
  return (
    <Card as="section" feature className="guided-card" aria-labelledby="guided-h" aria-live="polite" data-testid="guided-making">
      <Card.Body>
        <p className="eyebrow">{t("guided.lead.eyebrow")}</p>
        <h1 id="guided-h">{t("guided.making.title", { lead: name })}</h1>
        {stopped ? (
          <div className="guided-recovery" role="alert" data-testid="guided-recovery" data-word={answer}>
            <p><b>{t(known ? `guided.recovery.title.${answer}` : "guided.recovery.title.other", { lead: name })}</b></p>
            {known ? <p className="guided-lead muted">{t(`guided.recovery.text.${answer}`, { lead: name })}</p> : <p className="guided-lead muted">{t(`onboarding.setup.answer.${answer}`)}</p>}
            <ComputerOnly><div className="cluster guided-actions">
              <Button variant="primary" disabled={ask.isPending || setup.isPending} onClick={answer === "no_session" ? openSession : again} data-testid="guided-recovery-button">
                {t(answer === "no_session" || answer === "start_unproven" ? `guided.recovery.button.${answer}` : "guided.recovery.try")}
              </Button>
            </div></ComputerOnly>
            <CommandsOnComputer />
            <p className="hint" data-testid="guided-support-word">{t("guided.recovery.word", { word: answer ?? "" })}</p>
          </div>
        ) : (
          <div className="guided-who"><span className="spinner" aria-hidden="true" /><span><b>{t("guided.starting.working")}</b> {t("guided.making.working", { lead: name, assistant: assistantName })}</span></div>
        )}
        {lead.drafts ? (
          <div className="guided-rules" data-testid="guided-rules-result">
            {lead.drafts.created > 0 ? <p className="hint">{t("guided.making.rules", { count: lead.drafts.created })}</p> : null}
            {lead.drafts.skipped.map((s) => <p className="hint" role="status" key={s.name} data-testid="guided-rule-refused">{t("guided.making.rulesRefused", { name: s.name, reason: s.reason })}</p>)}
          </div>
        ) : null}
        <ul className="guided-progress" data-testid="guided-making-progress">
          {rows.map((r) => (
            <li key={r.key} data-state={r.state} data-step={r.key}>
              {r.state === "done" ? <Icon name="check" size="sm" /> : r.state === "now" ? <span className="spinner" aria-hidden="true" /> : r.state === "stopped" ? <Icon name="alert" size="sm" /> : <span className="guided-dot" aria-hidden="true" />}
              <span>{t(`guided.making.${r.key}`, { lead: name, project: lead.project })}</span>
              <span className="hint">{r.key === "trust" && r.state === "todo" ? t("guided.making.yourTurn") : r.state === "todo" ? t("guided.progress.next") : t(`guided.progress.${r.state}`)}</span>
            </li>
          ))}
        </ul>
      </Card.Body>
    </Card>
  );
}

export function FirstTaskCard({ road, onDone }: { road: RoadState; onDone: (to: string) => void }) {
  const { t } = useT();
  const lead = road.lead;
  const [title, setTitle] = useState("");
  /* false: nothing failed; else the sentence, the server's own for a refused typed title (CL-624: the title stays) */
  const [failed, setFailed] = useState<string | false>(false);
  const create = useCreateTicket();
  if (!lead) return null;
  const go = () => {
    setFailed(false);
    create.mutate({ project: lead.slug, title: title.trim(), assigneeId: lead.name, kind: "task" }, {
      onSuccess: (res) => { writeRoad({ taskDone: true }); onDone(`/t/${encodeURIComponent(res.ticket.key)}`); },
      onError: (e) => setFailed(typedTextRefusal(e) ?? t(failureKey(e, "guided.task.failed"))),
    });
  };
  const skip = () => { writeRoad({ taskDone: true }); onDone(`/p/${encodeURIComponent(lead.slug)}`); };
  return (
    <Card as="section" feature className="guided-card" aria-labelledby="guided-h" data-testid="guided-task">
      <Card.Body>
        <p className="eyebrow">{t("guided.task.eyebrow")}</p>
        <h1 id="guided-h">{t("guided.task.title", { lead: lead.name })}</h1>
        <Field id="guided-ttitle" label={t("guided.task.what", { lead: lead.name })} value={title} maxLength={200} placeholder={t("guided.task.placeholder")} autoComplete="off" onChange={(e) => setTitle(e.target.value)} />
        <Card variant="notice">
          <Card.Body>
            <p className="notice-text"><span className="notice-title">{t("guided.task.next")}</span></p>
            <ol className="guided-steps-list">{[1, 2, 3, 4].map((n) => <li key={n}>{t(`guided.task.step${n}`, { lead: lead.name })}</li>)}</ol>
          </Card.Body>
        </Card>
        {failed !== false ? <p className="hint" role="alert">{failed}</p> : null}
        <div className="cluster guided-actions">
          <Button variant="primary" aria-disabled={title.trim() === "" || undefined} disabled={create.isPending} onClick={() => title.trim() !== "" && go()} data-testid="guided-give">{t("guided.task.give", { lead: lead.name })}</Button>
          <Button variant="ghost" onClick={skip}>{t("guided.task.skip")}</Button>
        </div>
      </Card.Body>
    </Card>
  );
}
