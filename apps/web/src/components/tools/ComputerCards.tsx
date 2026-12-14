/* Settings → This computer (CL-459, CL-768): this computer's card, in plain words (CL-456). A row that could not be checked names the
   cause and the one action; the report access keys (with Revoke: a leaked key must be revocable) and the technical label live in the
   "Advanced" fold. Compositions of the five primitives only. */
import { useRef } from "react";
import { Link } from "react-router-dom";
import { useRevokeHostKey } from "../../api/tools";
import type { MachineToolsOut, ToolKeyOut } from "../../api/toolsTypes";
import type { TeamSnapshot } from "../../api/types";
import { useT } from "../../i18n";
import { CommandOnly, usePhoneFlow } from "../../mobile/flow";
import { Button, Card, Chip, Field } from "../primitives";
import { ConfirmRow, useConfirm } from "../settings/confirm";
import { useToast } from "../Toast";
import { CAUSE_KEYS, computerView, type PlainRow } from "./computersModel";
import { FIXES, STATES, useAgo } from "./HostCard";

const DOCTOR = "crewhub doctor --report";

export function agentCount(team: TeamSnapshot | undefined, session: string): number {
  return team?.sessions.find((s) => s.name === session)?.agents.length ?? 0;
}

/* The sentence that says what to do about a cause. Two of them point at "the command below"; a phone shows no command, so it says to check again on the computer. */
export function useFixText(fix: string, thing?: string): string {
  const { t } = useT();
  const phone = usePhoneFlow();
  const key = phone && fix === "computers.fix.report" ? "computers.fix.phone" : phone && fix === "computers.fix.folder" ? "computers.fix.folderPhone" : fix;
  return thing === undefined ? t(key) : t(key, { thing });
}

function Cause({ cause, thing }: { cause: NonNullable<PlainRow["cause"]>; thing: string }) {
  const { t } = useT();
  const fix = useFixText(CAUSE_KEYS[cause].fix, thing);
  return <>
    <small data-testid="cause">{t(CAUSE_KEYS[cause].what, { thing })}</small>
    <small data-testid="fix">{fix}</small>
  </>;
}

function ThingRow({ row }: { row: PlainRow }) {
  const { t } = useT();
  const phone = usePhoneFlow(); // CL-474: the fix lines of a tool are shell commands (brew install, claude auth login); a phone shows the state only
  const name = row.known ? t(row.name) : row.name;
  const word = row.state === "unknown" ? t("computers.state.unchecked") : t(STATES[row.state === "ok" && row.softwareOnly ? "installed" : row.state]!);
  const fixKey = row.fix ? FIXES[`${row.fix}.${row.state}`] : undefined;
  return <li data-testid={`thing-${row.key}`} data-state={row.state}>
    <div className="check-row">
      <span className="check-name">{name}{row.version ? <span className="subtle"> {row.version}</span> : null}{row.cause ? <Cause cause={row.cause} thing={name} /> : fixKey && !phone ? <small>{t(fixKey)}</small> : null}</span>
      <Chip.Check state={row.state}>{word}</Chip.Check>
    </div>
  </li>;
}

function KeyRow({ host, k }: { host: MachineToolsOut; k: ToolKeyOut }) {
  const { t } = useT();
  const ago = useAgo();
  const { toast, toastError } = useToast();
  const revoke = useRevokeHostKey();
  const confirm = useConfirm();
  const live = k.revokedAt === null;
  const item = useRef<HTMLLIElement>(null);
  const now = Date.now();
  return <li className="tools-key" data-testid={`key-${k.fingerprint}`} data-live={live} ref={item} tabIndex={-1}>
    <span className="cell-mono">{k.fingerprint}</span>
    <span className="subtle">{t("tools.key.created", { age: ago(k.createdAt, now) })} · {k.lastUsedAt ? t("tools.key.used", { age: ago(k.lastUsedAt, now) }) : t("tools.key.neverUsed")}</span>
    {live ? (confirm.open
      ? <ConfirmRow confirm={confirm} disabled={revoke.isPending} question={t("tools.revoke.question", { fingerprint: k.fingerprint })}
          onConfirm={() => revoke.mutate({ hostId: host.id, fingerprint: k.fingerprint }, { onSuccess: () => { toast(t("tools.revoked", { fingerprint: k.fingerprint })); item.current?.focus(); confirm.close(); }, onError: (e) => { toastError(e); confirm.close(); } })} />
      : <Button variant="danger" size="sm" ref={confirm.trigger} aria-label={t("tools.revoke.for", { fingerprint: k.fingerprint })} onClick={confirm.ask}>{t("tools.revoke")}</Button>)
      : <Chip>{t("tools.key.revokedAt", { age: ago(k.revokedAt!, now) })}</Chip>}
  </li>;
}

export function ComputerCard({ host, now, team }: { host: MachineToolsOut; now: number; team: TeamSnapshot | undefined }) {
  const { t } = useT();
  const ago = useAgo();
  const view = computerView(host, now);
  const noticeFix = useFixText(view.notice ? CAUSE_KEYS[view.notice].fix : "computers.fix.report");
  const titleId = `computer-${host.id}`;
  const sessions = host.herdr?.sessions ?? [];
  return <Card as="section" aria-labelledby={titleId} data-testid={`computer-${host.id}`}>
    <Card.Header title={t("computers.this")} titleId={titleId} />
    <Card.Body className="tools-facts">
      <span data-testid="checked">{host.receivedAt ? t("computers.checked", { age: ago(host.receivedAt, now) }) : t("computers.neverChecked")}</span>
    </Card.Body>
    {view.notice ? <Card.Body className="computer-notice">
      <p className="notice-text" data-testid="computer-notice" data-cause={view.notice}>
        <span className="notice-title">{t(CAUSE_KEYS[view.notice].what, { thing: t("computers.thisLower"), age: host.receivedAt ? ago(host.receivedAt, now) : "" })}</span>
        <span className="notice-hint">{noticeFix}</span>
      </p>
      <CommandOnly><Field control="code" id={`doctor-${host.id}`} label={t("computers.run")} value={DOCTOR} /></CommandOnly>
    </Card.Body> : null}
    {view.rows.length ? <ul className="list check-list" aria-label={t("computers.has", { name: t("computers.this") })}>{view.rows.map((row) => <ThingRow key={row.key} row={row} />)}</ul> : null}
    {sessions.length ? <Card.Body>
      <h3 className="tools-keys-title">{t("computers.sessions")}</h3>
      <ul className="tools-keys" data-testid="computer-sessions">{sessions.map((s) => <li key={s.name} className="tools-key">
        <strong>{s.name}</strong>
        <span className="subtle">{s.running ? t("computers.session.running") : t("computers.session.stopped")} · {t("computers.session.agents", { n: agentCount(team, s.name) })}</span>
        <Link to="/team">{t("computers.session.open")}</Link>
      </li>)}</ul>
    </Card.Body> : null}
    <Card.Body>
      <details className="tools-advanced">
        <summary>{t("computers.advanced")}</summary>
        {host.os ? <p className="subtle">{t("tools.facts", { os: host.os, arch: host.arch ?? "?", version: host.doctorVersion ?? "?" })}</p> : null}
        <h3 className="tools-keys-title">{t("computers.keys")}</h3>
        {host.keys.length ? <ul className="tools-keys">{host.keys.map((k) => <KeyRow key={k.fingerprint} host={host} k={k} />)}</ul> : <p className="subtle">{t("tools.key.none")}</p>}
      </details>
    </Card.Body>
  </Card>;
}
