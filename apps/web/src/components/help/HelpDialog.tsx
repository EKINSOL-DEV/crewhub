/* The Help overview (CL-15): every shortcut, rendered from the registry, and a link to the explainer video. A native
   modal <dialog> (its behaviour is `useCardDialog`: the browser makes the page behind inert, Escape closes it, focus wraps inside and goes back to
   whatever opened it), and screen readers announce it as a dialog. The content is a Card; the buttons are Buttons. */
import { useRef } from "react";
import { useT } from "../../i18n";
import { GROUP_ORDER, SHORTCUTS, type Shortcut, type ShortcutGroup } from "../../state/shortcuts";
import { Icon } from "../Icon";
import { Button, Card, useCardDialog } from "../primitives";
import { TICKET_KEY } from "../richtext/keys";
import { McpHelp } from "./McpHelp";
import "./help.css";

/** The public explainer video (CL-705): English, as the app's UI is; served by crewhub.dev at a fixed address. The ONE place it is written. */
export const EXPLAINER_VIDEO_URL = "https://crewhub.dev/video/explainer-en.mp4";

/** Where the explainer video is, set at BUILD time by VITE_EXPLAINER_URL: an https address, or (CL-491) an in-app ticket road of exactly the
    shape `/t/<KEY>`, the key a whole ticket key (`TICKET_KEY`, the web's ticket-key halves of `richtext/keys.ts`). UNSET (the release build sets
    none): the public video, EXPLAINER_VIDEO_URL (CL-705). An EMPTY value (an operator's opt-out, as CL-491 wanted for a local build) or anything
    else: NO link (CL-491 step 2: the old default was a ticket of one install, a dead link in every other install). */
export type ExplainerTarget = { kind: "ticket"; to: string } | { kind: "external"; href: string };
export function explainerTarget(override?: string): ExplainerTarget | null {
  if (override === undefined) return { kind: "external", href: EXPLAINER_VIDEO_URL };
  if (override && /^https:\/\//.test(override)) return { kind: "external", href: override };
  const road = override ? /^\/t\/([^/]+)$/.exec(override) : null;
  if (road && TICKET_KEY.test(road[1])) return { kind: "ticket", to: override as string };
  return null;
}
const TARGET = explainerTarget(import.meta.env.VITE_EXPLAINER_URL as string | undefined);

/* Literal keys (no template), so the i18n key check sees each one. */
const GROUP_TITLE: Record<ShortcutGroup, string> = {
  go: "shortcuts.group.go",
  create: "shortcuts.group.create",
  general: "shortcuts.group.general",
  board: "shortcuts.group.board",
  ticket: "shortcuts.group.ticket",
};

function Keys({ s }: { s: Shortcut }) {
  const { t } = useT();
  return (
    <span className="help-keys">
      {s.keys.map((k, i) => (
        <span key={`${k}-${i}`}>
          {i > 0 && s.run ? <span className="help-then">{t("shortcuts.then")}</span> : null}
          <kbd className="kbd">{k}</kbd>
        </span>
      ))}
    </span>
  );
}

export function HelpDialog({ open, onClose, target = TARGET }: { open: boolean; onClose: () => void; target?: ExplainerTarget | null }) {
  const { t } = useT();
  const closeButton = useRef<HTMLButtonElement>(null);
  const dialog = useCardDialog({ open, onClose, backdrop: true, initialFocus: closeButton });
  return (
    <dialog {...dialog} className="card-dialog" aria-labelledby="help-title" data-testid="help-dialog">
      <Card>
        <Card.Header
          title={t("shortcuts.title")}
          titleId="help-title"
          action={<Button ref={closeButton} variant="ghost" size="sm" iconOnly icon={<Icon name="x" />} aria-label={t("shortcuts.close")} onClick={onClose} />}
        />
        <Card.Body>
          <p className="help-intro">{t("shortcuts.intro")}</p>
          {GROUP_ORDER.map((group) => {
            const rows = SHORTCUTS.filter((s) => s.group === group);
            return (
              <section key={group} className="help-group" aria-labelledby={`help-group-${group}`}>
                <h3 className="help-group-title" id={`help-group-${group}`}>{t(GROUP_TITLE[group])}</h3>
                <dl className="help-list">
                  {rows.map((s) => (
                    <div key={s.id} className="help-row" data-shortcut={s.id}>
                      <dt><Keys s={s} /></dt>
                      <dd>{t(s.label)}</dd>
                    </div>
                  ))}
                </dl>
              </section>
            );
          })}
          <McpHelp />
        </Card.Body>
        {target ? (
          <Card.Footer>
            {target.kind === "ticket" ? (
              <Button variant="link" to={target.to} onClick={onClose} data-testid="help-video">{t("shortcuts.video")}</Button>
            ) : (
              <Button variant="link" href={target.href} target="_blank" rel="noreferrer noopener" data-testid="help-video">{t("shortcuts.video")}</Button>
            )}
          </Card.Footer>
        ) : null /* CL-491 step 2: no link set at build time, no footer: no empty bar and no dead link */}
      </Card>
    </dialog>
  );
}
