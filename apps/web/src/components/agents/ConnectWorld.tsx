/* L1 (CrewHub World): one button in Settings > Agents, "Connect CrewHub World", so nobody has to find the fields of "New external bot". It makes
   the external bot `crewhub-world` as a VIEWER (the installation's reads and the event stream, never a write; no project to pick: a viewer is
   not scoped by member projects), registers one access key made in this browser (`botKey.ts`: only the digest leaves) and shows the key ONCE,
   exactly as the other key dialogs do (`KeyOnce`), with where to paste it: the world's Connect screen. When a bot of that name exists, the same
   card offers "New access key" for it (the road of the agent's page) and never a second bot. When that bot is NOT a viewer (an older bot of the
   same name that can write), the card hands out no key at all: it explains and links to the bot's page. Composed of the existing AgentDialog, Card, Field
   and Button; no new primitive, no CSS. */
import { agentKeys } from "../../api/keys";
import { addAgentKey, createAgent } from "../../api/agents";
import { useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError } from "../../api/client";
import type { AgentDetailOut } from "../../api/types";
import { useT } from "../../i18n";
import { Button, Card, Field } from "../primitives";
import { AgentDialog } from "./ActionDialog";
import { agentPath, type Inventory } from "./AgentFacts";
import { canMakeKey, makeKey } from "./botKey";
import { KeyOnce } from "./ExternalBot";

/** The bot's name and display name. One installation has one of it: a second bot is never made. */
export const WORLD_BOT = "crewhub-world";
export const WORLD_BOT_DISPLAY_NAME = "CrewHub World";

/** Where CrewHub World's Connect screen is: the world's host on this computer (its port 5180), unless the web was built with
    `VITE_CREWHUB_WORLD_URL`: an https address, or an http one on this computer only. Anything else falls back to the default. The address
    is never read from the network or from the page's own one. */
export const WORLD_URL_DEFAULT = "http://127.0.0.1:5180/";
const LOCAL_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]"]);
export function worldUrl(override?: string): string {
  if (!override) return WORLD_URL_DEFAULT;
  try {
    const url = new URL(override);
    const ok = url.protocol === "https:" || (url.protocol === "http:" && LOCAL_HOSTS.has(url.hostname));
    return ok ? url.href : WORLD_URL_DEFAULT;
  } catch {
    return WORLD_URL_DEFAULT;
  }
}
const WORLD_URL = worldUrl(import.meta.env.VITE_CREWHUB_WORLD_URL as string | undefined);

/** The world's bot, when the installation has it (by name; the display name may differ). */
export function worldBotOf(agents: AgentDetailOut[]): AgentDetailOut | undefined {
  return agents.find((a) => a.id === WORLD_BOT);
}

/** The card in Settings > Agents: what the button does, and the button. Four states: no bot yet (Connect), the viewer exists (New access key),
    the bot is disabled or is not a viewer (its page: the owner enables it there, or sees what it is; no key is offered for a bot that can write). */
export function ConnectWorldCard({ data }: { data: Inventory }) {
  const { t } = useT();
  const [open, setOpen] = useState(false);
  const existing = worldBotOf(data.agents);
  const vars = { name: WORLD_BOT };
  const pageOnly = existing !== undefined && (existing.disabled || !existing.viewer);
  const action = existing && pageOnly
    ? <Button size="sm" to={agentPath(existing.id)} data-testid="world-connect-button">{t("agents.world.openBot")}</Button>
    : <Button size="sm" onClick={() => setOpen(true)} data-testid="world-connect-button">{t(existing ? "agents.external.newKey" : "agents.world.connect")}</Button>;
  return <>
    <Card as="section" aria-labelledby="world-title" data-testid="world-connect">
      <Card.Header title={t("agents.world.title")} titleId="world-title" action={action} />
      <Card.Body>
        <p>{t(existing ? (!existing.viewer ? "agents.world.notViewer" : existing.disabled ? "agents.world.disabledText" : "agents.world.existsText") : "agents.world.text", vars)}</p>
      </Card.Body>
    </Card>
    {open ? <ConnectWorldDialog existing={existing} onClose={() => setOpen(false)} /> : null}
  </>;
}

type Step = "create" | "key";

/** The dialog: one button makes the bot (when it does not exist) and a key, then shows the key once with where to paste it. "Try again" never
    repeats the create (the ref remembers it), so a failed key step never makes a second bot. */
export function ConnectWorldDialog({ existing, onClose }: { existing?: AgentDetailOut; onClose: () => void }) {
  const { t } = useT();
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<Step | null>(null);
  const [refused, setRefused] = useState<string | null>(null); // the server's own sentence for a 409 (the bot is no viewer any more)
  const [secret, setSecret] = useState<string | null>(null);
  const created = useRef(existing !== undefined);
  const secure = canMakeKey();

  async function make() {
    setBusy(true);
    setFailed(null);
    setRefused(null);
    let step: Step = "create";
    try {
      if (!created.current) {
        await createAgent({ name: WORLD_BOT, displayName: WORLD_BOT_DISPLAY_NAME, external: true, viewer: true });
        created.current = true;
      }
      step = "key";
      const made = await makeKey(); // a new key on every try: only the digest leaves this browser
      await addAgentKey(WORLD_BOT, made.digest, true); // the server checks, in the write, that the agent IS a viewer now
      setSecret(made.key); // after the 201 and not before
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setRefused(e.message);
      setFailed(step); // a 409 (the bot is no viewer any more) shows on the reloaded card, which offers no key for it
    } finally {
      setBusy(false);
      void qc.invalidateQueries({ queryKey: agentKeys.inventory });
    }
  }

  if (secret !== null) {
    return <AgentDialog title={t("agents.external.keyTitle", { name: WORLD_BOT_DISPLAY_NAME })} onClose={onClose}>
      <div className="stack" data-testid="world-key">
        <KeyOnce secret={secret} />
        <h3 className="section-title">{t("agents.world.paste")}</h3>
        <p>{t("agents.world.pasteText")}</p>
        <Field control="code" label={t("agents.world.address")} value={WORLD_URL} hint={t("agents.world.addressHint")} />
        <div><Button href={WORLD_URL} target="_blank" rel="noopener noreferrer" data-testid="world-open">{t("agents.world.open")}</Button></div>
        <h3 className="section-title">{t("agents.reader.forBot")}</h3>
        <p>{t("agents.viewer.forBotText", { limit: "600" })}</p>
      </div>
      <Button variant="primary" onClick={onClose}>{t("agents.external.keyDone")}</Button>
    </AgentDialog>;
  }
  return <AgentDialog title={existing ? t("agents.external.newKeyTitle", { name: existing.displayName }) : t("agents.world.connect")} onClose={onClose}>
    <div className="stack">
      <p>{existing ? t("agents.external.newKeyText") : t("agents.world.makeText", { name: WORLD_BOT })}</p>
      {!secure ? <p role="alert">{t("agents.external.insecure")}</p> : null}
      {refused ? <p role="alert">{refused}</p> : failed ? <p role="alert">{t("agents.external.failedAt", { step: t(`agents.external.step.${failed}`) })}</p> : null}
      <Button variant="primary" disabled={busy || !secure} onClick={() => void make()} data-testid="world-make">
        {t(existing ? "agents.external.makeKey" : busy ? "agents.external.working" : "agents.world.make")}
      </Button>
    </div>
  </AgentDialog>;
}
