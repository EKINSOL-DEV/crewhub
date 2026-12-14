/* CL-610.10: what a submit button that is switched off is still waiting for. One short sentence in the kit's hint text, next to the button: the FIRST missing thing, in the
   form's own words. A form's checks are written ONCE, here, in the order a person should meet them, each as [is it missing?, i18n key]; both layouts of the form call the
   same function. The first check that is missing is shown, and nothing is drawn when none is, so a form's component takes no branch for it. The rule it serves is in
   styles/kit.css ("never only by a disabled button"). */
import { useT } from "../i18n";

export type Check = readonly [missing: boolean, key: string];

/** The key of the first missing thing, or null. The ONE helper every form uses. */
export const firstMissing = (checks: readonly Check[]): string | null => checks.find(([missing]) => missing)?.[1] ?? null;

export function MissingHint({ checks }: Readonly<{ checks: readonly Check[] }>) {
  const { t } = useT();
  const key = firstMissing(checks);
  return key === null ? null : <output className="hint" data-testid="missing-hint">{t(key)}</output>;
}

/** New ticket (both layouts): the title (a missing project is a toast on press, not part of the disabled state). */
export const ticketChecks = (title: string, uploading: boolean): Check[] => [[title.trim() === "", "missing.ticketTitle"], [uploading, "missing.upload"]];

/** Make a login code (Settings > Terminals, both layouts): the account password. */
export const terminalsChecks = (password: string): Check[] => [[password === "", "missing.terminalsPassword"]];

/** Add a label (a project's Labels card, both layouts): its name; none for a read-only (archived) project, whose whole form is off. */
export const labelChecks = (name: string, readOnly: boolean): Check[] => [[!readOnly && name.trim() === "", "missing.labelName"]];

/** A new report: title, then summary. */
export const reportChecks = (title: string, summary: string, uploading: boolean): Check[] =>
  [[title.trim() === "", "missing.reportTitle"], [summary.trim() === "", "missing.reportSummary"], [uploading, "missing.upload"]];

/** A scheduled task (both layouts): its name, then what it should do; none when the form is read-only (it has no Save then). */
export function ScheduledMissing({ name, instruction, readOnly }: Readonly<{ name: string; instruction: string; readOnly: boolean }>) {
  return <MissingHint checks={readOnly ? [] : [[name.trim() === "", "missing.scheduledName"], [instruction.trim() === "", "missing.scheduledInstruction"]]} />;
}

/** Attach tickets to a milestone (both layouts): at least one ticket picked. */
export const attachChecks = (picked: number): Check[] => [[picked === 0, "missing.attachTickets"]];

/** Start my assistant, in the order the card is filled: the program (empty when no agent software is ready on this computer), then a model id, then one the server would take
   (`bad` is the card's own rule for it). */
export const assistantChecks = (kind: string, modelId: string, bad: boolean): Check[] => [[kind === "", "missing.assistantProgram"], [modelId === "", "missing.modelId"], [bad, "missing.modelIdBad"]];
