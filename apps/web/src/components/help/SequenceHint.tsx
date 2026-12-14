/* The which-key style hint (CL-15): while a two-key shortcut is half typed, a small panel floats at the top centre with the
   key pressed and the keys that can follow, from the registry. It never takes the focus or the pointer (a fixed Card
   variant, `card-float`), it drains a thin bar over the time the sequence lives, and it is hidden from assistive tech: the
   announcement is a separate polite live region that says the same in words. */
import { useT } from "../../i18n";
import { SEQUENCE_MS, type Shortcut } from "../../state/shortcuts";
import { Card } from "../primitives";
import "./help.css";

export interface Hint {
  prefix: readonly string[];
  options: readonly Shortcut[];
}

export function SequenceHint({ hint }: { hint: Hint | null }) {
  const { t } = useT();
  const words = hint
    ? t("shortcuts.hint.live", {
        prefix: hint.prefix.join(" "),
        options: hint.options.map((s) => `${s.keys[hint.prefix.length]}, ${t(s.label)}`).join("; "),
      })
    : "";
  return (
    <>
      {/* Present from the start, so a screen reader notices the text arriving. */}
      <div className="sr-only" role="status" aria-live="polite" data-testid="sequence-live">
        {words}
      </div>
      {hint ? (
        <Card variant="float" className="sequence-hint" aria-hidden="true" data-testid="sequence-hint">
          <Card.Body className="sequence-hint-body">
            <div className="sequence-hint-head">
              <span className="sequence-hint-prefix">
                {hint.prefix.map((k, i) => (
                  <kbd className="kbd" key={`${k}-${i}`}>{k}</kbd>
                ))}
              </span>
              <span className="sequence-hint-then">{t("shortcuts.hint.then")}</span>
            </div>
            <ul className="sequence-hint-list">
              {hint.options.map((s) => (
                <li key={s.id} data-shortcut={s.id}>
                  <kbd className="kbd">{s.keys[hint.prefix.length]}</kbd>
                  <span>{t(s.label)}</span>
                </li>
              ))}
            </ul>
          </Card.Body>
          {/* Keyed by the prefix: a new sequence restarts the drain. */}
          <span className="sequence-hint-drain" key={hint.prefix.join("")} style={{ animationDuration: `${SEQUENCE_MS}ms` }} />
        </Card>
      ) : null}
    </>
  );
}
