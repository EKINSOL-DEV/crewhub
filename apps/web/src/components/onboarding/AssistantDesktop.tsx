/* CL-350 S2 (CL-399): the lead step in the DESKTOP app: the app starts the assistant itself, after the owner's click. What the card shows is what the server will run (its plan: the assistant's
   name, its herdr session and its folder, with the owner's three choices: program, model, effort); the click carries the plan's digest, so a plan that moved (another tab) is refused with
   nothing started. What comes back is fixed words, one sentence each. The one human step stays human: when the run says a folder is not trusted yet, "Open in Terminal" opens Terminal
   there (CL-400) and the person answers the program's own question and types /exit. The copy fields of the terminal road stay, behind "Show me how". A server never gets this. */
import { useState } from "react";
import { useModels } from "../../api/models";
import { useTools } from "../../api/tools";
import { hasTrustRoute, needsTrust, useDesktopAssistant, useOpenTrustTerminal, startRefusal, useStartAssistant, useTrustCard, type AnswerWord, type StartRefusal } from "../../api/desktopAssistant";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { PROGRAMS, readyPrograms } from "../settings/projects/leadFields";
import { ModelChoiceFields } from "../settings/projects/ModelChoiceFields";
import { useModelChoice } from "../settings/projects/useModelChoice";
import { Button, Card, Field } from "../primitives";
import { CommandOnly, CommandsOnComputer } from "../../mobile/flow";

const PASSED: ReadonlySet<string> = new Set(["ok", "already_running", "restarted"]); // answers that need no explaining line

export function AssistantDesktop({ setupCommand, trustCommand }: { setupCommand: string; trustCommand: string }) {
  const { t } = useT();
  const assistant = useDesktopAssistant(true);
  const start = useStartAssistant();
  const trust = useOpenTrustTerminal();
  const models = useModels(true);
  const tools = useTools(true).data;
  const [how, setHow] = useState(false);
  const [refused, setRefused] = useState<StartRefusal | null>(null);
  const data = assistant.data;
  const plan = data?.plan ?? null;
  const run = data?.run ?? null;
  const programs = (readyPrograms(tools) ?? [...PROGRAMS]).filter((p) => data === undefined || data.kinds.includes(p));
  // CL-665 (PR 2): the same derivation as "Start my assistant" (AssistantRoad), written once in the shared hook with that form's rules
  const choice = useModelChoice({ models, programs, noEffort: "medium", programNoEffort: "medium" });
  const { kind, modelId, effort, otherModel, modelBad } = choice;
  const trustRoute = hasTrustRoute(data);
  const trustCard = useTrustCard(plan?.name ?? "", trustRoute && plan !== null && run !== null && needsTrust(run));
  const running = run?.state === "running" || start.isPending;
  const ready = plan !== null && kind !== "" && !modelBad && !running;
  const go = () => {
    if (!ready || !plan) return;
    setRefused(null);
    start.mutate({ kind, model: modelId, effort, planDigest: plan.digest }, {
      onError: (e) => setRefused(startRefusal(e)),
    });
  };
  const answerText = (word: AnswerWord) => t(`onboarding.setup.answer.${word}`);
  return (
    <div className="wizard-group" data-testid="assistant-desktop">
      <p className="notice-text"><span className="notice-title"><Icon name="bot" size="sm" />{t("onboarding.assistant.desktop.title")}</span><span className="notice-hint">{t("onboarding.assistant.desktop.text")}</span></p>
      {assistant.isError ? <p className="hint" role="alert">{t("onboarding.assistant.desktop.loadError")}</p> : null}
      {data && plan === null ? <p className="hint" role="status" data-testid="assistant-noplan">{t("onboarding.assistant.desktop.noplan")}</p> : null}
      {plan ? (
        <Card variant="notice" data-testid="assistant-plan">
          <Card.Body>
            <div className="wizard-group">
            <p className="notice-text"><span className="notice-title">{t("onboarding.assistant.desktop.plan")}</span></p>
            <dl className="owner-card-facts">
              <div><dt>{t("onboarding.assistant.desktop.name")}</dt><dd>{plan.name}</dd></div>
              <div><dt>{t("onboarding.assistant.desktop.session")}</dt><dd>{plan.session}</dd></div>
              <div><dt>{t("onboarding.assistant.desktop.folder")}</dt><dd>{plan.folder}</dd></div>
            </dl>
            <ModelChoiceFields choice={choice} layout="row" disabled={running} ids={{ kind: "assistant-kind", model: "assistant-model", effort: "assistant-effort", other: "assistant-model-other" }}
              labels={{ kind: t("onboarding.assistant.desktop.program"), model: t("onboarding.assistant.desktop.model"), otherModel: t("onboarding.assistant.desktop.otherModel"), effort: t("onboarding.assistant.desktop.effort"), modelId: t("onboarding.assistant.desktop.modelId") }}
              idError={otherModel !== "" && modelBad ? t("onboarding.assistant.desktop.modelBad") : undefined} />
            <div className="notice-actions"><Button variant="primary" aria-disabled={!ready || undefined} disabled={running} onClick={go} data-testid="assistant-start">{running ? t("onboarding.assistant.desktop.running") : t("onboarding.assistant.desktop.start")}</Button></div>
            {refused ? <p className="hint" role="alert" data-testid="assistant-refused">{"sentence" in refused ? refused.sentence : t(`onboarding.assistant.desktop.refused.${refused.word}`)}</p> : null}
            </div>
          </Card.Body>
        </Card>
      ) : null}
      {run && run.state !== "idle" ? (
        <Card variant="notice" role="status" data-testid="assistant-run" data-state={run.state}>
          <Card.Body>
            <div className="wizard-group">
            <p className="notice-text"><span className="notice-title">{run.state === "running" ? t("onboarding.assistant.desktop.runningTitle") : run.state === "unknown" ? t("onboarding.assistant.desktop.unknownTitle") : t("onboarding.assistant.desktop.doneTitle")}</span></p>
            {run.steps.length > 0 ? (
              <ul className="checklist-items" data-testid="assistant-steps">
                {run.steps.map((s, i) => (
                  <li key={`${s.step}-${i}`} data-state={s.answer === "ok" || s.answer === "already_running" ? "done" : "todo"}>
                    <Icon name={s.answer === "ok" || s.answer === "already_running" ? "check" : "alert"} />
                    <span><strong>{t(`onboarding.setup.step.${s.step}`)}</strong> {answerText(s.answer)}</span>
                  </li>
                ))}
              </ul>
            ) : null}
            {run.state === "finished" && run.answer && !PASSED.has(run.answer) ? <p className="hint" data-testid="assistant-answer">{t("onboarding.assistant.desktop.answerLine", { word: run.answer, text: answerText(run.answer) })}</p> : null}
            {run.state === "unknown" ? <p className="hint">{t("onboarding.assistant.desktop.unknownText")}</p> : null}
            {needsTrust(run) && plan ? (
              <div className="wizard-group" data-testid="assistant-trust">
                <p className="notice-text"><span className="notice-title"><Icon name="folder" size="sm" />{t("onboarding.assistant.desktop.trust.title")}</span><span className="notice-hint">{t("onboarding.assistant.desktop.trust.text")}</span></p>
                {trustRoute ? null : <Field control="code" id="assistant-trust-line" label={t("onboarding.assistant.desktop.trust.line")} value={trustCommand} />}
                {trustRoute && trust.data?.mode === "plain" && trustCard.data ? <CommandOnly><Field control="code" id="assistant-trust-line" label={t("onboarding.assistant.desktop.trust.line")} value={trustCard.data.line} /></CommandOnly> : null}
                {trustRoute ? <div className="notice-actions">
                  <Button size="sm" variant="primary" disabled={trust.isPending || !trustCard.data} onClick={() => trustCard.data && trust.mutate({ agent: plan.name, digest: trustCard.data.digest })} data-testid="assistant-trust-open">{t("onboarding.assistant.desktop.trust.open")}</Button>
                </div> : null}
                {trust.isSuccess ? <p className="hint" role="status" data-testid="assistant-trust-opened">{t(trust.data.mode === "plain" ? "onboarding.assistant.desktop.trust.openedPlain" : "onboarding.assistant.desktop.trust.opened")}</p> : null}
                {trust.isError ? <p className="hint" role="alert">{t("onboarding.assistant.desktop.trust.failed")}</p> : null}
              </div>
            ) : null}
            </div>
          </Card.Body>
        </Card>
      ) : null}
      <CommandOnly><div><Button size="sm" variant="ghost" expanded={how} onClick={() => setHow(!how)} data-testid="assistant-how">{t("onboarding.assistant.desktop.how")}</Button></div></CommandOnly>
      <CommandsOnComputer />
      {how ? (
        <div className="wizard-group" data-testid="assistant-how-body">
          <Field control="code" id="lead-setup-command" label={t("onboarding.lead.folder.step1")} value={setupCommand} />
          <Field control="code" id="lead-trust-command" label={t("onboarding.lead.folder.step2")} value={trustCommand} hint={t("onboarding.lead.folder.step2hint")} />
        </div>
      ) : null}
    </div>
  );
}
