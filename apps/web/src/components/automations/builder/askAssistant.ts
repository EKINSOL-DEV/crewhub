/* CL-493: "Ask your assistant for help" in the automation builder. It puts ONE line in the message field of the Chat with the installation's assistant (the agent the SERVER names,
   never a constant) and opens that Chat; nothing is sent, the person reads the line, adds to it and presses Send. A draft that already holds text keeps it (`prefillDraft` puts the
   line under it, and not twice). The button shows only where the Chat can open that agent: the dock opens only an enabled lead of its own list, so a button for anyone else would do nothing. */
import { useAssistant } from "../../../api/assistant";
import { useT } from "../../../i18n";
import { useAskInChat } from "../../bubbles/queries";

export function useAskAssistant(projectName: string, ruleName: string): (() => void) | null {
  const { t } = useT();
  const assistant = useAssistant().data?.assistant ?? null;
  const name = ruleName.trim();
  const line = name ? t("automations.ask.line", { name, project: projectName }) : t("automations.ask.lineNew", { project: projectName });
  return useAskInChat(assistant?.id, line);
}
