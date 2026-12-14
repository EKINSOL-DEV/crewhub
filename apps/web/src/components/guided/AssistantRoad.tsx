/* CL-419: steps 2 and 3 of the guided road (desktop app): Start my assistant, the progress in sentences, the trust step, and "ready". Everything the app can do it does after ONE click on
   the card (CL-398/399 routes, through the hooks of `api/desktopAssistant.ts`); the one human step, answering Claude's own trust question, stays the person's (CL-400: Terminal is
   opened, nothing is typed or pressed for them). What comes back is fixed words, one sentence each. The commands a person could type are under a fold. Primitives only. */
import { usePageLayout } from "../../mobile/layout";
import { hasTrustRoute, needsTrust, useDesktopAssistant, useOpenTrustTerminal, useTrustCard, type AnswerWord, type AssistantOut, type AssistantRun, type StartRefusal, type StepWord } from "../../api/desktopAssistant";
import { useTools } from "../../api/tools";
import { useModels } from "../../api/models";
import { useT } from "../../i18n";
import { Avatar } from "../Avatar";
import { Icon } from "../Icon";
import { MissingHint, assistantChecks } from "../MissingHint";
import { PROGRAMS, readyPrograms } from "../settings/projects/leadFields";
import { ModelChoiceFields } from "../settings/projects/ModelChoiceFields";
import { useModelChoice } from "../settings/projects/useModelChoice";
import { SETUP_COMMAND, TRUST_COMMAND } from "../onboarding/LeadStep";
import { Button, Card, Field } from "../primitives";
import { CommandOnly, CommandsOnComputer, ComputerOnly } from "../../mobile/flow";
import { GuidedRoad } from "./GuidedRoad";
import { writeRoad } from "./roadStore";

const GOOD: readonly AnswerWord[] = ["ok", "already_running", "restarted"];
const isGood = (word: AnswerWord) => GOOD.includes(word);
const STEP_ORDER: readonly StepWord[] = ["doctor", "herdr_session", "assistant", "postman"];

/** Which card the road shows: `start` (nothing running), `starting`, `trust` (the folder is not trusted yet), `ready`, or `stopped` (a run ended on a word that is not a good one). */
export type RoadView = "start" | "starting" | "trust" | "ready" | "stopped";
export function viewOf(data: AssistantOut | undefined, pending: boolean): RoadView {
  const run = data?.run;
  if (pending || run?.state === "running") return "starting";
  if (!run || run.state === "idle") return "start";
  if (run.state === "unknown") return "stopped";
  if (needsTrust(run)) return "trust";
  if (run.answer !== null && isGood(run.answer) && run.steps.every((s) => isGood(s.answer))) return "ready";
  return "stopped";
}

export interface Choice { kind: string; model: string; effort: string }

/** The program, model and effort the card offers (the same validators the lane write uses; a model never starts with a flag character): the shared hook with this form's rules (CL-665). */
export function useChoice(data: AssistantOut | undefined) {
  const models = useModels(true);
  const tools = useTools(true).data;
  const programs = (readyPrograms(tools) ?? [...PROGRAMS]).filter((p) => data === undefined || data.kinds.includes(p));
  return useModelChoice({ models, programs, noEffort: "medium", programNoEffort: "medium" });
}
export type ChoiceState = ReturnType<typeof useChoice>;

const copyProps = (t: (k: string) => string) => ({ copyLabel: t("guided.copy"), copiedText: t("guided.copied"), refusedText: t("guided.copyRefused") });

/** The terminal road, folded away (design question E): `crewhub setup` and the trust line, for a person who would rather type. */
export function TerminalFold() {
  const { t } = useT();
  return (
    <><CommandsOnComputer /><CommandOnly><Card variant="accordion" data-testid="guided-fold">
      <Card.Summary>{t("guided.fold")}</Card.Summary>
      <Card.Body>
        <Field control="code" id="guided-setup-command" label={t("guided.fold.setup")} value={SETUP_COMMAND} {...copyProps(t)} />
        <Field control="code" id="guided-trust-command" label={t("guided.fold.trust")} value={TRUST_COMMAND} {...copyProps(t)} />
      </Card.Body>
    </Card></CommandOnly></>
  );
}

export function StartCard({ data, choice, onStart, busy, refused }: { data: AssistantOut | undefined; choice: ChoiceState; onStart: () => void; busy: boolean; refused: StartRefusal | null }) {
  const { t } = useT();
  const plan = data?.plan ?? null;
  const ready = plan !== null && choice.kind !== "" && !choice.modelBad && !busy;
  return (
    <Card as="section" feature className="guided-card" aria-labelledby="guided-h" data-testid="guided-start">
      <Card.Body>
        <p className="eyebrow">{t("guided.assistant.eyebrow")}</p>
        <h1 id="guided-h">{t("guided.assistant.title")}</h1>
        <p className="guided-lead muted">{t("guided.assistant.lead")}</p>
        {data && plan === null ? <p className="hint" role="status" data-testid="guided-noplan">{t("guided.assistant.noPlan")}</p> : null}
        {plan ? (
          <>
            <Field id="guided-name" label={t("guided.assistant.name")} value={plan.name} readOnly hint={t("guided.assistant.nameHint")} />
            <ModelChoiceFields choice={choice} layout="choice" disabled={busy} ids={{ kind: "guided-kind", model: "guided-model", effort: "guided-effort", other: "guided-model-other" }}
              labels={{ kind: t("guided.assistant.program"), model: t("guided.assistant.model"), otherModel: t("guided.assistant.otherModel"), effort: t("guided.assistant.effort"), modelId: t("guided.assistant.modelId") }} />
            <p className="hint">{t("guided.assistant.folder", { folder: plan.folder })}</p>
            <ComputerOnly><div className="cluster guided-actions">
              <Button variant="primary" aria-disabled={!ready || undefined} disabled={busy} onClick={() => ready && onStart()} data-testid="guided-start-button">{t("guided.assistant.start")}</Button>
              <MissingHint checks={assistantChecks(choice.kind, choice.modelId, choice.modelBad)} />
              <span className="hint">{t("guided.assistant.takes")}</span>
            </div></ComputerOnly>
            {refused ? <p className="hint" role="alert" data-testid="guided-refused">{"sentence" in refused ? refused.sentence : t(`guided.assistant.refused.${refused.word}`)}</p> : null}
          </>
        ) : null}
        <TerminalFold />
      </Card.Body>
    </Card>
  );
}

/** The run as sentences: one row per step in the design's order, done / now / next; a step that stopped says why in its own sentence (the fixed word's). */
export function StartingCard({ name, run, working }: { name: string; run: AssistantRun | null; working: boolean }) {
  const { t } = useT();
  const answers = new Map<StepWord, AnswerWord>((run?.steps ?? []).map((s) => [s.step, s.answer]));
  const firstOpen = STEP_ORDER.find((s) => !answers.has(s) || !isGood(answers.get(s) as AnswerWord));
  const rows = STEP_ORDER.map((step) => {
    const word = answers.get(step);
    const state = word !== undefined && isGood(word) ? "done" : word !== undefined ? "stopped" : step === firstOpen && working ? "now" : "todo";
    return { step, word, state };
  });
  return (
    <Card as="section" feature className="guided-card" aria-labelledby="guided-h" aria-live="polite" data-testid="guided-starting">
      <Card.Body>
        <p className="eyebrow">{t("guided.assistant.eyebrow")}</p>
        <h1 id="guided-h">{t("guided.starting.title", { name })}</h1>
        <div className="guided-who"><span className="spinner" aria-hidden="true" /><span><b>{t("guided.starting.working")}</b></span></div>
        <ul className="guided-progress" data-testid="guided-progress">
          {rows.map((r) => (
            <li key={r.step} data-state={r.state} data-step={r.step}>
              {r.state === "done" ? <Icon name="check" size="sm" /> : r.state === "now" ? <span className="spinner" aria-hidden="true" /> : r.state === "stopped" ? <Icon name="alert" size="sm" /> : <span className="guided-dot" aria-hidden="true" />}
              <span>
                <b>{t(`guided.progress.${r.step}`, { name })}</b>
                {r.word !== undefined && (r.word === "restarted" || r.state === "stopped") ? <><br /><span className="hint" data-testid={`guided-answer-${r.step}`}>{t(`onboarding.setup.answer.${r.word}`)}</span></> : null}
              </span>
              <span className="hint">{t(`guided.progress.${r.state === "todo" ? "next" : r.state}`)}</span>
            </li>
          ))}
        </ul>
        <p className="hint">{t("guided.starting.next", { name })}</p>
        <div className="cluster guided-actions"><Button variant="primary" disabled>{t("guided.starting.nextButton")}</Button><span className="hint">{t("guided.starting.opens", { name })}</span></div>
      </Card.Body>
    </Card>
  );
}

/** A run that ended on a word that is not a good one: the word's own sentence and one button, the same start again (it is safe: nothing is done twice). */
export function StoppedCard({ run, onAgain, busy }: { run: AssistantRun; onAgain: () => void; busy: boolean }) {
  const { t } = useT();
  const bad = run.steps.find((s) => !isGood(s.answer))?.answer ?? run.answer;
  return (
    <Card as="section" feature className="guided-card" aria-labelledby="guided-h" role="alert" data-testid="guided-stopped">
      <Card.Body>
        <h1 id="guided-h">{t("guided.stopped.title")}</h1>
        <p className="guided-lead muted">{run.state === "unknown" || bad === null ? t("guided.unknown") : t(`onboarding.setup.answer.${bad}`)}</p>
        <ComputerOnly><div className="cluster guided-actions"><Button variant="primary" disabled={busy} onClick={onAgain}>{t("guided.stopped.again")}</Button></div></ComputerOnly>
        <TerminalFold />
      </Card.Body>
    </Card>
  );
}

/** Step 3, the one human step: Terminal opens (nothing is typed there), the person answers Claude's own question. Then ONE click makes the app look again (it runs the same start, which reads the trust itself). */
export function TrustStepCard({ name, onRecheck, checking, still }: { name: string; onRecheck: () => void; checking: boolean; still: boolean }) {
  const { t } = useT();
  const route = hasTrustRoute(useDesktopAssistant(true).data);
  const card = useTrustCard(name, route);
  const open = useOpenTrustTerminal();
  return (
    <Card as="section" feature className="guided-card" aria-labelledby="guided-h" data-testid="guided-trust">
      <Card.Body>
        <p className="eyebrow">{t("guided.trust.eyebrow")}</p>
        <h1 id="guided-h">{t("guided.trust.title", { name })}</h1>
        <p className="guided-lead muted">{t("guided.trust.lead")}</p>
        {route ? null : <ol className="guided-steps-list" data-testid="guided-trust-copy">
          <li><Field control="code" id="guided-trust-line" label={t("guided.trust.pasteLine")} value={TRUST_COMMAND} {...copyProps(t)} /></li>
          <li>{t("guided.trust.yes")}</li>
          <li>{t("guided.trust.exit")}</li>
        </ol>}
        {route ? <ComputerOnly><ol className="guided-steps-list">
          <li><Button disabled={open.isPending || !card.data} onClick={() => card.data && open.mutate({ agent: name, digest: card.data.digest })} data-testid="guided-trust-open">{t("guided.trust.open")}</Button></li>
          {open.data?.mode === "plain" && card.data ? <CommandOnly><li><Field control="code" id="guided-trust-line" label={t("guided.trust.pasteLine")} value={card.data.line} {...copyProps(t)} /></li></CommandOnly> : null}
          <li>{t("guided.trust.yes")}</li>
          <li>{t("guided.trust.exit")}</li>
        </ol></ComputerOnly> : null}
        {open.isSuccess ? <p className="hint" role="status" data-testid="guided-trust-opened">{t(open.data.mode === "plain" ? "guided.trust.openedPlain" : "guided.trust.opened")}</p> : null}
        {open.isError ? <p className="hint" role="alert">{t("guided.trust.failed")}</p> : null}
        <div className="guided-who"><span className="spinner" aria-hidden="true" /><span>{t("guided.trust.waiting")}</span></div>
        {still ? <p className="hint" role="status" data-testid="guided-trust-still">{t("guided.trust.still")}</p> : null}
        <ComputerOnly><div className="cluster guided-actions"><Button variant="primary" disabled={checking} onClick={onRecheck} data-testid="guided-trust-done">{checking ? t("guided.trust.checking") : t("guided.trust.done")}</Button></div></ComputerOnly>
        <TerminalFold />
      </Card.Body>
    </Card>
  );
}

export function ReadyCard({ name, kind, model, onMake, onLater }: { name: string; kind: string; model: string; onMake: () => void; onLater: () => void }) {
  const { t } = useT();
  const phone = usePageLayout(); // CL-610.10: a phone has no dock and no sidebar; the assistant is under Chat there
  return (
    <Card as="section" feature className="guided-card" aria-labelledby="guided-h" data-testid="guided-ready">
      <Card.Body>
        <p className="eyebrow">{t("guided.ready.eyebrow")}</p>
        <h1 id="guided-h">{t("guided.ready.title", { name })}</h1>
        <div className="guided-ready"><Avatar kind="agent" name={name} size="lg" /><div><b>{name}</b><p className="hint">{t("guided.ready.facts", { program: kind, model })}</p></div></div>
        <p className="guided-lead muted">{t(phone ? "guided.ready.lead.phone" : "guided.ready.lead", { name })}</p>
        <div className="cluster guided-actions"><Button variant="primary" onClick={onMake} data-testid="guided-make">{t("guided.ready.make")}</Button><Button variant="ghost" onClick={onLater}>{t("guided.ready.later")}</Button></div>
        {phone ? null : <p className="hint">{t("guided.ready.laterHint")}</p>}
      </Card.Body>
    </Card>
  );
}

/** Steps 2 and 3 of the road as ONE component: it owns the choice (program, model, effort) so a second start (after the trust step) carries the same, and shows the card the run calls for. */
export function AssistantRoad({ data, loadError, pending, refused, rechecked, onStart, onMake, onLater }: {
  data: AssistantOut | undefined; loadError: boolean; pending: boolean; refused: StartRefusal | null; rechecked: boolean;
  onStart: (body: { kind: string; model: string; effort: string; planDigest: string }) => void; onMake: () => void; onLater: () => void;
}) {
  const { t } = useT();
  const choice = useChoice(data);
  const view = viewOf(data, pending);
  const plan = data?.plan ?? null;
  const name = plan?.name ?? "";
  const go = () => {
    if (!plan) return;
    writeRoad({ choice: { kind: choice.kind, model: choice.modelId, effort: choice.effort } }); // the first lead runs the same program (CL-419 slice 2)
    onStart({ kind: choice.kind, model: choice.modelId, effort: choice.effort, planDigest: plan.digest });
  };
  const current = view === "trust" ? "trust" : view === "ready" ? "lead" : "assistant";
  return (
    <GuidedRoad current={current} detail={{ account: t("guided.rail.account.done"), assistant: view === "ready" ? t("guided.rail.assistant.done", { name }) : undefined, trust: view === "ready" ? t("guided.rail.trust.done") : undefined }}>
      {loadError && !data ? <p className="hint" role="alert">{t("guided.assistant.loadError")}</p> : null}
      {view === "start" ? <StartCard data={data} choice={choice} onStart={go} busy={pending} refused={refused} /> : null}
      {view === "starting" ? <StartingCard name={name} run={data?.run ?? null} working /> : null}
      {view === "trust" ? <TrustStepCard name={name} onRecheck={go} checking={pending} still={rechecked && !pending} /> : null}
      {view === "stopped" && data ? <StoppedCard run={data.run} onAgain={go} busy={pending} /> : null}
      {view === "ready" ? <ReadyCard name={name} kind={choice.kind} model={choice.modelId} onMake={onMake} onLater={onLater} /> : null}
    </GuidedRoad>
  );
}
