/* CL-291: the "make a lead" block of the New project wizard (a screen part, only Field variants and Buttons). Name, Program, Model, Effort, Folder, Session and Where fill ONE
   line for the assistant (LeadHandOff sends it as the owner's chat message; the owner's Confirm click stays) and ONE command for the owner's own terminal.
   While the hand-off is in flight the fields are frozen and the block polls the agents list every 3 s (not in a hidden tab); when an agent of that name with the lead role appears
   it is selected (the page says it is ready). The assistant not running, or the chat off: it says so and keeps the command. CL-605: a Role field (hidden without roles) fills in the
   role's model and effort; while they are unchanged the line and the command name the role (`--role`), once edited the model and effort. */
import { useEffect, useState } from "react";
import { useTools } from "../../../api/tools";
import { useModels } from "../../../api/models";
import { isLiveLead, type AgentOut } from "../../../api/types";
import { useT } from "../../../i18n";
import { newSessionCommand, type Where } from "../../placement/placement";
import { isAnother, sessionOf, sessionProblem, SessionPicker, useRunningSessions, WherePicker, type SessionValue } from "../../placement/Pickers";
import { Button, Field } from "../../primitives";
import { LeadHandOff } from "./LeadHandOff";
import { usualPlace } from "./folders";
import { defaultName, folderProblem, leadLine, leadNewFullCommand, nameProblem, readyPrograms, type LeadFields, type Program } from "./leadFields";
import { ModelChoiceFields } from "./ModelChoiceFields";
import { RoleField, stillTheRole, useRolesFor } from "./RoleField";
import { useModelChoice } from "./useModelChoice";
import type { AgentProfileOut } from "../../../api/types";

const POLL_MS = 3000;

export function NewLeadBlock({ slug, root, home, agents, assistant, chatOn, refetch, onReady }: {
  slug: string; root: string; home: string | null; agents: AgentOut[]; assistant: AgentOut | null; chatOn: boolean; refetch: () => unknown; onReady: (id: string) => void;
}) {
  const { t } = useT();
  const [existing] = useState(() => new Set(agents.map((a) => a.id))); // the names taken when the block opened

  const [name, setName] = useState<string | null>(null);
  const [pickedFolder, setFolder] = useState<string | null>(null);
  const [pickedSession, setSession] = useState<SessionValue | null>(null);
  const [where, setWhere] = useState<Where>("tab");
  const [sent, setSent] = useState(false);
  const [ready, setReady] = useState<string | null>(null);
  const [role, setRole] = useState<AgentProfileOut | null>(null); // CL-605 (R1): always starts on "No role"

  const tools = useTools(true).data;
  const programs = readyPrograms(tools);
  const models = useModels(true);
  const sessions = useRunningSessions(true);

  const nameV = name ?? defaultName(slug);
  /* CL-665 (PR 3): the same rules as "Start my assistant" (the guided road): no effort list = medium, an empty model id is wrong, "Another model" always offered, no model list = "Another model". */
  const choice = useModelChoice({ models, programs: programs ?? [], noEffort: "medium", start: role ? { model: role.model, effort: role.effort ?? undefined } : undefined });
  const { kind, modelId, effort, otherModel, modelBad, setKind, clearPicks } = choice;
  const roles = useRolesFor(kind);
  const pickRole = (r: AgentProfileOut | null) => { setRole(r); clearPicks(); }; // the role's model and effort become the start; they stay editable
  const pickKind = (v: Program) => { setRole(null); setKind(v); }; // another program clears the role
  const folder = pickedFolder ?? (root.trim() !== "" ? root.trim() : home ? usualPlace(home, slug) : "");
  const session: SessionValue = pickedSession ?? { pick: sessions === null ? "" : sessions.includes("default") ? "default" : (sessions[0] ?? ""), name: "" };
  const another = isAnother(session, sessions);

  const nameBad = nameProblem(nameV, existing);
  const folderBad = folderProblem(folder, home);
  const sessionBad = sessionProblem(session, sessions) || (another && session.name.trim() === "");
  const problems = nameBad !== null || modelBad || folderBad !== null || sessionBad;

  /* CL-605: while the form holds the role's own model and effort, the line and the command name the role (the lead's `lead new --role` reads them); once edited, the model and effort. */
  const fields: LeadFields = { name: nameV, kind: kind as Program | "", model: modelId, effort, folder, session: another ? "" : sessionOf(session, sessions), where, role: stillTheRole(role, modelId, effort) ? role.key : undefined };
  const line = leadLine(t, fields);
  const command = leadNewFullCommand(fields);

  /* After the owner sent the line: look for the agent every 3 s, but not while the page is hidden. */
  useEffect(() => {
    if (!sent || ready !== null) return;
    const id = setInterval(() => { if (document.visibilityState === "visible") void refetch(); }, POLL_MS);
    return () => clearInterval(id);
  }, [sent, ready, refetch]);
  useEffect(() => {
    if (ready === null && nameBad === null && agents.some((a) => a.id === nameV && isLiveLead(a))) { setReady(nameV); onReady(nameV); }
  }, [agents, nameV, nameBad, ready, onReady]);

  if (ready !== null) return null; // the page shows "<name> is ready: Continue" and selects the lead

  const set = <T,>(f: (v: T) => void) => f;
  return (
    <section className="wizard-group" aria-labelledby="new-lead-title" data-testid="new-lead">
      <p className="wizard-lead" id="new-lead-title"><strong>{t("newlead.title")}</strong></p>
      <p className="hint">{t("newlead.intro")}</p>
      <fieldset className="wizard-group" disabled={sent}>
      <div className="form-row">
        <Field label={t("newlead.name")} id="nl-name" value={nameV} maxLength={32} onChange={(e) => set(setName)(e.target.value)} error={nameBad ? t(`newlead.name.${nameBad}`) : undefined} hint={t("newlead.name.hint")} />
        {programs !== null && programs.length === 0 ? null : programs === null ? null : (
          <Field control="select" label={t("newlead.program")} id="nl-program" value={kind} onChange={(e) => pickKind(e.target.value as Program)} hint={t("newlead.program.hint")}>
            {programs.map((p) => <option key={p} value={p}>{t(`tools.${p}`)}</option>)}
          </Field>
        )}
      </div>
      {programs !== null && programs.length === 0 ? <p className="hint" data-testid="new-lead-no-program">{t("newlead.program.none")}</p> : null}
      <RoleField id="nl-role" roles={roles} value={role} onPick={pickRole} />
      <ModelChoiceFields choice={choice} layout="row" ids={{ model: "nl-model", effort: "nl-effort", other: "nl-model-other" }} hints={{ model: t("newlead.model.hint") }}
        labels={{ model: t("newlead.model"), otherModel: t("newlead.model.other"), effort: t("newlead.effort"), modelId: t("newlead.model.otherLabel") }}
        idError={modelBad && otherModel.trim() !== "" ? t("newlead.model.bad") : undefined} />
      <Field label={t("newlead.folder")} id="nl-folder" value={folder} maxLength={512} onChange={(e) => set(setFolder)(e.target.value)} error={folderBad ? t(`newlead.folder.${folderBad}`) : undefined} hint={t("newlead.folder.hint")} />
      <div className="form-row" data-testid="ask-placement">
        <SessionPicker id="ask-session" label={t("placement.session.label")} value={session} onChange={set(setSession)} sessions={sessions} emptyLabel={t("placement.session.assistantOwn")} hint={sessions ? t("placement.session.runningHint") : undefined} />
        <WherePicker id="ask-where" label={t("placement.where.label")} value={where} onChange={set(setWhere)} hint={t("newlead.where.hint")} />
      </div>
      </fieldset>
      {another ? (
        <div className="wizard-group" data-testid="ask-new-session">
          <p className="hint">{t("placement.new.text")}</p>
          <Field control="code" id="ask-new-session-command" label={t("placement.new.command")} value={newSessionCommand(session.name)} />
        </div>
      ) : (
        <>
          {assistant && chatOn ? (
            <LeadHandOff assistant={assistant} line={line} command={command} disabled={problems} onActive={setSent} />
          ) : (
            <>
              <Field control="code" id="ask-assistant-command" label={t("newlead.command.label")} value={command} />
              {assistant ? <p className="hint" data-testid="ask-chat-off">{t("wizard.ask.chatOff")}</p> : <p className="hint" data-testid="ask-no-assistant">{t("wizard.ask.noAssistant")}</p>}
            </>
          )}
        </>
      )}
      <div className="notice-actions">
        <Button size="sm" variant="ghost" onClick={() => void refetch()}>{t("wizard.ask.refresh")}</Button>
        <span className="hint">{t("wizard.ask.refreshHint")}</span>
      </div>
    </section>
  );
}
