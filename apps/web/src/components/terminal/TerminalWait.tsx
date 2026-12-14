/* The View terminal button under an agent's terminal-wait message (CL-532 slice G). The button belongs to the message's AUTHOR and to nobody else: the agent it opens is read from the author of the message, never from
   a field in it, and it shows only for an agent author whose terminal can be opened (`canOpen`, the owner's `AgentOut.terminal`). Without it the fixed sentence of the message stands alone. Clicking only OPENS the
   read-only view (slice F): the message never enables input, presses a key or answers anything. */
import type { DmMessage } from "../../api/types";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Button } from "../primitives";
import "./terminal.css";

export function TerminalWait({ message, canOpen, onOpen }: { message: Pick<DmMessage, "kind" | "author">; canOpen: (authorId: string) => boolean; onOpen: (author: { id: string; name: string }) => void }) {
  const { t } = useT();
  const { author } = message;
  if (message.kind !== "terminal_wait" || author.kind !== "agent" || !canOpen(author.id)) return null;
  return (
    <Button size="sm" className="terminal-wait-open" icon={<Icon name="terminal" size="sm" />} data-testid="terminal-wait-open" onClick={() => onOpen({ id: author.id, name: author.displayName })}>
      {t("terminal.open")}
    </Button>
  );
}
