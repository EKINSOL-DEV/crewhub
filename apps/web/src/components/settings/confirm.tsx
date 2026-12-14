/* Inline confirmation for destructive row actions, made of Buttons only: the trigger button is swapped for
   "<question> [Confirm] [Cancel]". Focus moves to Cancel (the safe default), Escape or Cancel gives it back to the trigger. */
import { useEffect, useRef, useState, type ReactNode } from "react";
import { useT } from "../../i18n";
import { Button } from "../primitives";

export function useConfirm() {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const wasOpen = useRef(false);
  useEffect(() => {
    if (open) cancel.current?.focus();
    else if (wasOpen.current) trigger.current?.focus();
    wasOpen.current = open;
  }, [open]);
  return { open, ask: () => setOpen(true), close: () => setOpen(false), trigger, cancel };
}

export function ConfirmRow({ confirm, question, onConfirm, disabled }: { confirm: ReturnType<typeof useConfirm>; question: ReactNode; onConfirm: () => void; disabled?: boolean }) {
  const { t } = useT();
  return (
    <span
      className="confirm-row"
      role="group"
      aria-label={t("confirm.group")}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.stopPropagation();
          confirm.close();
        }
      }}
    >
      <span className="confirm-text muted text-sm">{question}</span>
      <Button variant="danger" size="sm" disabled={disabled} onClick={() => { confirm.close(); onConfirm(); }}>{t("confirm.confirm")}</Button>
      <Button size="sm" ref={confirm.cancel} onClick={confirm.close}>{t("common.cancel")}</Button>
    </span>
  );
}
