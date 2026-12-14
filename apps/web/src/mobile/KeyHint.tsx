/* CL-610.10: the hint in an editor's footer that names a keyboard shortcut ("Ctrl+Enter sends."). A phone has no Ctrl key, so the phone layout shows `phoneText` instead,
   or nothing; the element stays, because the footer's buttons are placed against it. */
import { usePageLayout } from "./layout";

export function KeyHint({ text, phoneText = "" }: { text: string; phoneText?: string }) {
  const phone = usePageLayout();
  return <span className="hint">{phone ? phoneText : text}</span>;
}
