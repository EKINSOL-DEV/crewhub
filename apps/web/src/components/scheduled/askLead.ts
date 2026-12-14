/* CL-497 S6: "New task" starts a talk with the PROJECT'S LEAD (the CL-493 road, `automations/builder/askAssistant.ts`, but to the project's lead and not the installation's assistant).
   It puts ONE line in the message field of the Chat with that lead and opens it; nothing is sent, the person reads the line, adds to it and presses Send. The button shows only where the Chat can
   open that lead: an admin, the Chat feature on, the lead an enabled lead of the dock's list. A line that is already in the draft is not added twice. */
import { useT } from "../../i18n";
import { useAskInChat } from "../bubbles/queries";

export function useAskLead(projectName: string, leadId: string | undefined): (() => void) | null {
  const { t } = useT();
  return useAskInChat(leadId, t("scheduled.ask.line", { project: projectName }));
}
