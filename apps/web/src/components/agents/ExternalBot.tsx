/* CL-314 (and L1, the viewer): an agent for an external bot (a bot on another machine that calls the API over HTTPS with its own key). Two dialogs, both the
   existing `AgentDialog` (card-dialog) with Field, Button and Card: "New external bot" (name, projects, then the key) and "New key" for a bot
   that exists. The key is made in this browser (`botKey.ts`), only its digest is sent, and it is shown ONCE after the server said 201: it lives in
   the state of the dialog that shows it (it is never in the query cache, storage, a URL or a log) and is gone when the dialog closes. */
import { agentKeys } from "../../api/keys";
import { addAgentKey, addAgentToProject, createAgent } from "../../api/agents";
import { nameKeyLikeRefusal } from "../../api/client";
import { useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useProjects } from "../../api/projects";
import { AGENT_NAME, type AgentDetailOut } from "../../api/types";
import { useT } from "../../i18n";
import { Button, Field } from "../primitives";
import { AgentDialog } from "./ActionDialog";
import { canMakeKey, makeKey } from "./botKey";

/** The key, shown once: the code Field with its Copy button and the line that says it cannot be shown again. Every dialog that shows a key
    shows it with this (the two here and "Connect CrewHub World", `ConnectWorld.tsx`). */
export function KeyOnce({ secret }: { secret: string }) {
  const { t } = useT();
  return <>
    <Field control="code" label={t("agents.external.keyLabel")} value={secret} copyLabel={t("agents.cli.copyKey")} />
    <p className="hint" data-testid="key-once">{t("agents.external.keyOnce")}</p>
  </>;
}

/** The text for the bot: how it calls the API. The address is the one this browser is on (window.location.origin), never one written in the code. */
function ForBot({ name, secret, reader, viewer }: { name: string; secret: string; reader?: boolean; viewer?: boolean }) {
  const { t } = useT();
  return <div className="stack">
    <KeyOnce secret={secret} />
    <h3 className="section-title">{t("agents.external.forBot")}</h3>
    <Field control="code" label={t("agents.external.address")} value={window.location.origin} />
    <Field control="code" label={t("agents.external.header")} value="Authorization: Bearer <key>" />
    <p>{t("agents.external.callText")}</p>
    {viewer ? <><h3 className="section-title">{t("agents.reader.forBot")}</h3><p>{t("agents.viewer.forBotText", { limit: "600" })}</p></>
    : reader ? <><h3 className="section-title">{t("agents.reader.forBot")}</h3><p>{t("agents.reader.forBotText", { limit: "60" })}</p></> : <>
    <h3 className="section-title">{t("agents.external.loop")}</h3>
    <ol>
      <li>{t("agents.external.loop1", { route: "GET /api/agents/me/queue" })}</li>
      <li>{t("agents.external.loop2", { ticket: "GET /api/tickets/<key>", message: "GET /api/dm/messages/<id>" })}</li>
      <li>{t("agents.external.loop3")}</li>
      <li>{t("agents.external.loop4", { route: "POST /api/deliveries/<id>/seen" })}</li>
    </ol>
    <h3 className="section-title">{t("agents.external.dm")}</h3>
    <p>{t("agents.external.dmText", {
      list: `GET /api/dm/threads/${name}/messages`,
      read: "GET /api/dm/messages/<id>",
      reply: "POST /api/dm/messages/<id>/reply",
      body: '{"bodyMarkdown": "…", "clientId": "…"}',
    })}</p></>}
  </div>;
}

type Step = "create" | "member" | "key";

export function ExternalBotDialog({ onClose }: { onClose: () => void }) {
  const { t } = useT();
  const qc = useQueryClient();
  const projects = useProjects();
  const list = (projects.data?.projects ?? []).filter((p) => !p.archivedAt);
  const [name, setName] = useState("");
  const [readOnly, setReadOnly] = useState(false);
  const [viewer, setViewer] = useState(false); // L1: one of the two, never both (the server and the database refuse the pair)
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<Step | null>(null);
  const [failedName, setFailedName] = useState<string | null>(null); // CL-681: the server's sentence for a refused name
  const [secret, setSecret] = useState<string | null>(null);
  // what is already done, so "try again" never repeats a step (the ref is what the next try reads, the state is what the page shows)
  const done = useRef<{ created: boolean; members: Set<string> }>({ created: false, members: new Set() });
  const [created, setCreated] = useState(false);
  const [members, setMembers] = useState<Set<string>>(new Set());
  const secure = canMakeKey();
  const bad = name !== "" && !AGENT_NAME.test(name);

  const toggle = (slug: string) => setPicked((now) => { const next = new Set(now); if (next.has(slug)) next.delete(slug); else next.add(slug); return next; });
  const all = list.length > 0 && list.every((p) => picked.has(p.slug));

  async function make() {
    setBusy(true);
    setFailed(null);
    setFailedName(null);
    let step: Step = "create";
    try {
      if (!done.current.created) {
        await createAgent({ name, displayName: name, external: true, ...(readOnly ? { reader: true } : {}), ...(viewer ? { viewer: true } : {}) });
        done.current.created = true;
        setCreated(true);
      }
      step = "member";
      for (const slug of picked) {
        if (done.current.members.has(slug)) continue;
        await addAgentToProject(name, slug);
        done.current.members.add(slug);
        setMembers(new Set(done.current.members));
      }
      step = "key";
      const made = await makeKey(); // a new key on every try: only the digest leaves this browser
      await addAgentKey(name, made.digest, viewer); // the server refuses a bot that is not what this dialog made
      setSecret(made.key); // after the 201 and not before
    } catch (e) {
      setFailed(step);
      setFailedName(nameKeyLikeRefusal(e));
    } finally {
      setBusy(false);
      void qc.invalidateQueries({ queryKey: agentKeys.inventory });
    }
  }

  if (secret !== null) {
    return <AgentDialog title={t("agents.external.keyTitle", { name })} onClose={onClose}>
      <ForBot name={name} secret={secret} reader={readOnly} viewer={viewer} />
      <Button variant="primary" onClick={onClose}>{t("agents.external.keyDone")}</Button>
    </AgentDialog>;
  }
  return <AgentDialog title={t("agents.external.newTitle")} onClose={onClose}><div className="stack">
    <p>{t("agents.external.intro")}</p>
    <Field label={t("agents.external.name")} value={name} onChange={(e) => setName(e.target.value.trim())} disabled={busy || created}
      hint={t("agents.external.nameHint")} error={bad ? t("agents.external.nameBad") : undefined} autoComplete="off" spellCheck={false} />
    <Field control="checkbox" label={t("agents.reader.label")} checked={readOnly} disabled={busy || created} onChange={() => { setReadOnly((v) => !v); setViewer(false); }} hint={t("agents.reader.hint")} />
    <Field control="checkbox" label={t("agents.viewer.label")} checked={viewer} disabled={busy || created} onChange={() => { setViewer((v) => !v); setReadOnly(false); }} hint={t("agents.viewer.hint")} />
    <Field control="custom" group labelId="external-projects" label={t("agents.external.projects")}>
      {list.length ? <>
        <div><Button size="sm" disabled={busy} onClick={() => setPicked(new Set(list.map((p) => p.slug)))} aria-pressed={all}>{t("agents.external.allProjects")}</Button></div>
        {list.map((p) => <Field key={p.id} control="checkbox" label={p.name} checked={picked.has(p.slug)} disabled={busy || members.has(p.slug)} onChange={() => toggle(p.slug)} />)}
      </> : <p className="subtle">{t("agents.external.noProjects")}</p>}
      <p className="hint">{t("agents.external.projectsHint")}</p>
      {readOnly || viewer ? null : <p className="hint">{t("agents.external.membersTruth")}</p>}
      {readOnly || viewer || picked.size > 0 ? null : <p className="hint">{t("agents.external.noneChosen")}</p>}
      {readOnly || viewer ? null : <p className="hint">{t("agents.external.readsAll")}</p>}
      {readOnly || viewer ? null : <p className="hint">{t("agents.external.wakesNobody")}</p>}
    </Field>
    {!secure ? <p role="alert">{t("agents.external.insecure")}</p> : null}
    {failed ? <p role="alert">{failedName ?? t("agents.external.failedAt", { step: t(`agents.external.step.${failed}`) })}</p> : null}
    <Button variant="primary" disabled={busy || !secure || !AGENT_NAME.test(name)} onClick={() => void make()}>{t(busy ? "agents.external.working" : "agents.external.make")}</Button>
  </div></AgentDialog>;
}

/** A new key for a bot that exists (the old keys stay until the owner revokes them under API keys). */
export function NewKeyDialog({ agent, onClose }: { agent: AgentDetailOut; onClose: () => void }) {
  const { t } = useT();
  const qc = useQueryClient();
  const [secret, setSecret] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const secure = canMakeKey();
  async function make() {
    setBusy(true);
    setFailed(false);
    try {
      const made = await makeKey();
      await addAgentKey(agent.id, made.digest, agent.viewer === true);
      setSecret(made.key);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
      void qc.invalidateQueries({ queryKey: agentKeys.inventory });
    }
  }
  if (secret !== null) {
    return <AgentDialog title={t("agents.external.keyTitle", { name: agent.displayName })} onClose={onClose}>
      <ForBot name={agent.id} secret={secret} reader={agent.reader} viewer={agent.viewer} />
      <Button variant="primary" onClick={onClose}>{t("agents.external.keyDone")}</Button>
    </AgentDialog>;
  }
  return <AgentDialog title={t("agents.external.newKeyTitle", { name: agent.displayName })} onClose={onClose}>
    <div className="stack">
      <p>{t("agents.external.newKeyText")}</p>
      {!secure ? <p role="alert">{t("agents.external.insecure")}</p> : null}
      {failed ? <p role="alert">{t("agents.controls.error")}</p> : null}
      <Button variant="primary" disabled={busy || !secure} onClick={() => void make()}>{t("agents.external.makeKey")}</Button>
    </div>
  </AgentDialog>;
}
