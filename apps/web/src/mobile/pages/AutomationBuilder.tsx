/* The automation builder (/p/:slug/automations/new and /:id/edit) on a phone (CL-474 slice 9c): three steps, one per screen: When, Which tickets, Then. The app bar
   names the step, a thin step bar shows where the person is, Back and Next stand at the bottom (Save on the last step). The state, the validator, the preview and the
   save are the desktop builder's own (`useBuilder`); the three parts are the desktop's `Slots`, one at a time. The steps' panes stay mounted, hidden, so a typed value
   lives on between steps. The name, "After saving" and "Ask your assistant for help" (CL-493: it opens the Chat with a line typed in) stand on the first step. A member reads: no settings, no Save. */
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Icon } from "../../components/Icon";
import { ArchivedBanner, ProjectLookupError } from "../../components/board/ArchivedProject";
import { useAskAssistant } from "../../components/automations/builder/askAssistant";
import { NeverDisclosure } from "../../components/automations/builder/NeverDisclosure";
import { PreviewPanel } from "../../components/automations/builder/PreviewPanel";
import { Slots, type SlotName } from "../../components/automations/builder/Slots";
import { sentenceOf } from "../../components/automations/sentence";
import { Button, Chip, Field } from "../../components/primitives";
import { useBuilder } from "../../pages/AutomationBuilder";
import { useT } from "../../i18n";
import { NO_ACTION, useAppBar } from "../appbar";
import { FormActions, StepBar, type StepState } from "../flow";
import { Notice, Unless } from "../../components/Notice";
import "../phone.css";
import "../../components/board/board.css";
import "../../components/automations/automations.css";
import "../../components/automations/builder/builder.css";
import "./projectphone.css";
import "./automations-phone.css";

const STEPS: readonly SlotName[] = ["when", "for", "then"];

/* CL-610.10: the automation to edit is not in the loaded list (deleted, or a wrong link). Then the page is the notice alone: no step bar, no "Loading…", no "Edit:" title. */
function isGone(editing: boolean, loaded: boolean, stored: unknown): boolean {
  return editing && loaded && !stored;
}

function barTitle(gone: boolean, steps: ReactNode, goneTitle: string): ReactNode {
  return gone ? goneTitle : steps;
}

function AutomationGone({ slug }: { slug: string }) {
  const { t } = useT();
  return <Notice title={t("automations.gone.title")} text={t("automations.builder.missing")} way={{ label: t("automations.gone.back"), to: `/p/${slug}/automations` }} testId="builder-gone" />;
}

export default function AutomationBuilderPhone() {
  const { t, slug, editing, project, projectState, viewOnly, schema, list, stored, agents, nameOf, changes, draft, setDraft, check, conflict, preview, previewer, readOnly, dirty, complete, canSave, errors, save, title, tryPreview, reload } = useBuilder();
  const ask = useAskAssistant(project?.name ?? slug, draft.name);
  const [step, setStep] = useState(0);
  const names = STEPS.map((s) => t(`automations.phone.step.${s}`));
  const stepName = names[step];
  const bar = useMemo(() => <>{title}<small>{t("automations.phone.step", { n: step + 1, total: STEPS.length, name: stepName })}</small></>, [t, title, step, stepName]);
  const gone = isGone(editing, list.isSuccess, stored);
  useAppBar({ title: barTitle(gone, bar, t("automations.gone.title")), action: NO_ACTION });
  /* A new step starts at its top, and a screen reader hears its name. */
  const first = useRef(true);
  useEffect(() => {
    if (first.current) { first.current = false; return; }
    window.scrollTo?.(0, 0);
    document.getElementById(`builder-step-${step}`)?.focus();
  }, [step]);

  const ready = schema && !(editing && !stored);
  const last = step === STEPS.length - 1;
  const states: { name: string; state: StepState }[] = STEPS.map((_, i) => ({ name: names[i], state: i < step ? "done" : i === step ? "current" : "pending" }));
  return (
    <main className="page phone-flow phone-builder phone-automations" data-testid="page-automation-builder" aria-label={title}>
      <Unless when={!gone}><AutomationGone slug={slug} /></Unless>
      <Unless when={gone}>
      <StepBar label={t("automations.phone.steps")} steps={states} />
      {project ? <p className="hint"><Chip>{project.name}</Chip> {viewOnly ? t("automations.builder.readOnly") : readOnly ? "" : dirty || !editing ? t("automations.builder.notSaved") : ""}</p> : null}
      {projectState.archived ? <ArchivedBanner project={projectState.archived} /> : null}
      {projectState.state === "missing" ? <p role="alert">{t("automations.notFound")}</p> : null}
      {stored?.proposedBy ? (
        <p className="automation-notice" data-testid="builder-proposed">
          <Chip>{t("automations.proposal.by", { name: nameOf(stored.proposedBy) })}</Chip>
          {stored.reason ? <span>{t("automations.proposal.reason", { reason: stored.reason })}</span> : null}
          {stored.changeOf ? <span data-testid="builder-change">{changes ? t("automations.proposal.change", { name: changes.name }) : t("automations.proposal.change.gone")}. {t("automations.proposal.change.hint")}</span> : null}
        </p>
      ) : null}
      {projectState.state === "error" ? <ProjectLookupError onRetry={projectState.retry} /> : !ready ? <p role="status">{t("automations.builder.loading")}</p> : (
        <>
          <section aria-label={t("automations.builder.sentence")}>
            <p className="eyebrow">{t("automations.builder.draft")}</p>
            <p className="sentence-lg" data-testid="builder-sentence">{draft.when && draft.actions.length > 0 ? sentenceOf(t, { when: draft.when, filters: draft.filters, actions: draft.actions, stopAfter: draft.stopAfter }) : t("automations.builder.when.choose")}</p>
          </section>
          {STEPS.map((s, i) => (
            <section key={s} className="phone-builder-pane" hidden={i !== step} aria-labelledby={`builder-step-${i}`} data-step={s}>
              <h1 className="phone-flow-title" id={`builder-step-${i}`} tabIndex={-1}>{names[i]}</h1>
              {s === "when" && !readOnly ? (
                <section className="builder-settings" aria-label={t("automations.builder.settings")}>
                  {ask ? <div><Button onClick={ask} data-testid="builder-ask">{t("automations.ask.button")}</Button></div> : null}
                  <Field label={t("automations.builder.name")} value={draft.name} maxLength={schema.limits.nameMax} placeholder={t("automations.builder.name.placeholder")} onChange={(e) => setDraft({ ...draft, name: e.target.value })} error={errors.find((e) => e.path === "name")?.message} data-testid="builder-name" />
                  {editing ? null : (
                    <Field control="select" label={t("automations.builder.after")} value={draft.state} onChange={(e) => setDraft({ ...draft, state: e.target.value as "on" | "off" })}>
                      <option value="on">{t("automations.builder.after.on")}</option>
                      <option value="off">{t("automations.builder.after.off")}</option>
                    </Field>
                  )}
                </section>
              ) : null}
              <Slots only={s} draft={draft} setDraft={setDraft} schema={schema} agents={agents} errors={errors} readOnly={readOnly} />
              {s === "then" ? (
                <>
                  <NeverDisclosure neverDo={schema.neverDo} />
                  {check?.ok ? <p className="subtle">{t("automations.builder.valid")}</p> : null}
                  {errors.length > 0 ? <p className="err-line" role="alert">{t("automations.builder.errors")}: {errors[0].message}</p> : null}
                  {readOnly ? null : <PreviewPanel preview={preview} pending={previewer.isPending} failed={previewer.isError} canTry={complete && check?.ok === true} onTry={tryPreview} />}
                  {!readOnly && !complete ? <p className="hint">{t("automations.builder.hint.empty")}</p> : null}
                </>
              ) : null}
            </section>
          ))}
        </>
      )}
      {conflict ? (
        <p className="automation-notice" role="alert" data-testid="builder-conflict">
          {t("automations.builder.conflict")}
          <Button size="sm" onClick={reload}>{t("automations.builder.conflict.reload")}</Button>
        </p>
      ) : null}
      {ready && projectState.state !== "error" ? (
        <FormActions label={t("automations.phone.steps")}>
          {step > 0 ? <Button icon={<Icon name="arrow-left" size="sm" />} onClick={() => setStep(step - 1)}>{t("automations.phone.back")}</Button> : null}
          {last ? (
            readOnly ? null : <Button variant="primary" onClick={save} disabled={!canSave} data-testid="builder-save">{editing ? t("automations.builder.saveChanges") : t("automations.builder.save")}</Button>
          ) : (
            <Button variant="primary" onClick={() => setStep(step + 1)}>{t("automations.phone.next")}<Icon name="arrow-right" size="sm" /></Button>
          )}
        </FormActions>
      ) : null}
      </Unless>
    </main>
  );
}
