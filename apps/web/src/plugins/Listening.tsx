/* CL-936: what a plugin without project access hears, said at its project switch before it goes on, and for one that is on and whose new version asks it for the first time.
   Nothing is heard until a person says yes here; a plugin with project access asks on its approval instead (PluginReviews). */
import "./plugins.css";
import { useState } from "react";
import { Button } from "../components/primitives";
import { useT } from "../i18n";

type Asks = { asksToListen: boolean; listens: boolean } | undefined;

/** `write` saves the switch; its second word is the yes, given in the same request. */
export function useListening(plugin: Asks, on: boolean, write: (on: boolean, listens: boolean) => void) {
  const [asking, setAsking] = useState(false);
  const asks = plugin?.asksToListen === true;
  return {
    toggle: (next: boolean) => (next && asks ? setAsking(true) : write(next, false)),
    shown: asks && (on || asking),
    hears: on && plugin?.listens === true,
    on,
    yes: () => { setAsking(false); write(true, true); },
    no: () => setAsking(false),
  };
}

export function Listening({ asked, admin, busy, testId }: { asked: ReturnType<typeof useListening>; admin: boolean; busy: boolean; testId: string }) {
  const { t } = useT();
  if (!asked.shown) return null;
  const said = t("plugins.review.listens");
  if (asked.hears) return <div className="plugin-listening"><p className="hint">{said}</p></div>;
  return (
    <div className="plugin-listening" role="group" aria-label={said} data-testid={testId}>
      <p>{said}</p>
      {asked.on ? <p className="hint">{t("plugins.listens.waits")}</p> : null}
      {admin ? (
        <div className="cluster">
          <Button variant="primary" size="sm" disabled={busy} onClick={asked.yes}>{t(asked.on ? "plugins.listens.allow" : "plugins.listens.switchOn")}</Button>
          {asked.on ? null : <Button size="sm" onClick={asked.no}>{t("common.cancel")}</Button>}
        </div>
      ) : null}
    </div>
  );
}
