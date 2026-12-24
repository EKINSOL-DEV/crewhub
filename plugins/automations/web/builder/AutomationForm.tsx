/* The builder's form (CL-496 S2): the proposal notice, the name, When / For / Then, the preview and the conflict line. The builder page (/automations/:id/edit) and the graph's side panel
   both draw it, so there is one form; what stands around it (the head, Cancel, Save) is theirs. It writes nothing: Save is `b.save`. */
import { Button, Chip, Field, ProjectLookupError } from "@crewhub/plugin-sdk/pages";
import { noticeOf, sentenceOf } from "../sentence";
import { NeverDisclosure } from "./NeverDisclosure";
import { PreviewPanel } from "./PreviewPanel";
import { Slots } from "./Slots";
import { useAskAssistant } from "./askAssistant";
import type { useBuilder } from "./useBuilder";

export function AutomationForm({ b }: { b: ReturnType<typeof useBuilder> }) {
  const { t, editing, project, projectState, schema, list, stored, agents, nameOf, changes, draft, setDraft, check, conflict, preview, previewer, readOnly, complete, errors, tryPreview, reload, slug } = b;
  const ask = useAskAssistant(project?.name ?? slug, draft.name);
  return (
    <>
      {stored?.proposedBy ? (
        <p className="automation-notice" data-testid="builder-proposed">
          <Chip>{t("automations.proposal.by", { name: nameOf(stored.proposedBy) })}</Chip>
          {stored.reason ? <span>{t("automations.proposal.reason", { reason: stored.reason })}</span> : null}
          {stored.changeOf ? <span data-testid="builder-change">{changes ? t("automations.proposal.change", { name: changes.name }) : t("automations.proposal.change.gone")}. {t("automations.proposal.change.hint")}</span> : null}
        </p>
      ) : null}
      {stored && noticeOf(t, stored) ? <p className="automation-notice" data-testid="builder-agent-removed">{noticeOf(t, stored, true)}</p> : null}
      {editing && list.isSuccess && !stored ? <p role="alert">{t("automations.builder.missing")}</p> : null}
      {projectState.state === "error" ? <ProjectLookupError onRetry={projectState.retry} /> : !schema || (editing && !stored) ? <p role="status">{t("automations.builder.loading")}</p> : (
        <div className="builder-body">
          <section className="builder-right" aria-label={t("automations.builder.sentence")}>
            {readOnly ? null : (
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
            )}
            <p className="eyebrow">{t("automations.builder.draft", { state: t(`automations.state.${stored?.state === "on" || stored?.state === "off" ? stored.state : "draft"}`) })}</p>
            <p className="sentence-lg" data-testid="builder-sentence">{draft.when && draft.actions.length > 0 ? sentenceOf(t, { when: draft.when, filters: draft.filters, actions: draft.actions, stopAfter: draft.stopAfter }) : t("automations.builder.when.choose")}</p>
            <Slots draft={draft} setDraft={setDraft} schema={schema} agents={agents} errors={errors} readOnly={readOnly} />
            <NeverDisclosure neverDo={schema.neverDo} />
            {check?.ok ? <p className="subtle">{t("automations.builder.valid")}</p> : null}
            {errors.length > 0 ? <p className="err-line" role="alert">{t("automations.builder.errors")}: {errors[0].message}</p> : null}
            {readOnly ? null : (
              <PreviewPanel preview={preview} pending={previewer.isPending} failed={previewer.isError} canTry={complete && check?.ok === true}
                onTry={tryPreview} />
            )}
          </section>
        </div>
      )}
      {conflict ? (
        <p className="automation-notice" role="alert" data-testid="builder-conflict">
          {t("automations.builder.conflict")}
          <Button size="sm" onClick={reload}>{t("automations.builder.conflict.reload")}</Button>
        </p>
      ) : null}
    </>
  );
}
