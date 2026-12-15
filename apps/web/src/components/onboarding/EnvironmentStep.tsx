/* The wizard's first step (CL-43 O5b): what the machine says about itself. One check row per tool (herdr, the agent tools, Docker) from
   THIS computer's report (CL-768: crewhub works with one computer, `thisComputer`), with the same rows as Settings → This computer; how long ago it reported; and, when nothing has reported or the
   admin wants a fresh reading, the command to run on the machine (`crewhub doctor --report`) as a field with a copy button. The step follows the
   reports by itself: a `host.reported` event refetches the tools and the steps' facts, and the hook polls every 30 s besides. Tailscale has
   its own step, so its row is not shown here. */
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useDesktopCommand, useReplaceDesktopCommand } from "../../api/desktop";
import { useTools } from "../../api/tools";
import type { CommandResponse } from "../../api/desktopTypes";
import { onboardingKey } from "../../api/keys";
import type { MachineToolsOut } from "../../api/toolsTypes";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { useNow, Row } from "../tools/HostCard";
import { hostRows, isStale } from "../tools/toolsModel";
import { thisComputer } from "../tools/computersModel";
import { Button, Card, Chip, Field } from "../primitives";
import { ClaudeInstallCard } from "./ClaudeInstallCard";
import { CommandOnly, CommandsOnComputer, ComputerOnly } from "../../mobile/flow";
import { useOwnActionVariant } from "./ownAction";
import type { StepBodyProps } from "./steps";
import { formatAgo, formatMoment } from "../../lib/time";

/* CL-332 (desktop app): the `crewhub` command at ~/.local/bin/crewhub is not the app's own. A dead wrapper (its program is gone) is offered for replacing, by the owner's click; another
   command that works is left alone and named, with the one line that runs the app's doctor. */
function CommandNotice({ command }: { command: CommandResponse }) {
  const { t } = useT();
  const { isOwner } = useSession();
  const replace = useReplaceDesktopCommand();
  const dead = command.state === "dead_wrapper";
  return (
    <Card variant="notice" state="attention" role="status" data-testid="env-command" data-state={command.state}>
      <Card.Body>
        <p className="notice-text">
          <span className="notice-title">{t(dead ? "onboarding.env.command.dead.title" : "onboarding.env.command.foreign.title")}</span>
          {dead && command.fingerprint ? <span className="subtle agent-where" data-testid="env-command-fingerprint">{t("onboarding.env.command.fingerprint", { fingerprint: command.fingerprint, size: String(command.size ?? "?"), when: command.modified ? formatMoment(new Date(command.modified * 1000).toISOString()) : "?" })}</span> : null}
          <span className="notice-hint">{t(dead ? "onboarding.env.command.dead.text" : "onboarding.env.command.foreign.text", { path: command.path ?? "", target: command.target ?? "" })}</span>
        </p>
        {dead ? (
          <div className="notice-actions">
            <ComputerOnly>{isOwner && command.fingerprint ? <Button size="sm" disabled={replace.isPending} onClick={() => replace.mutate(command.fingerprint ?? "")}>{t("onboarding.env.command.replace")}</Button> : <span className="subtle">{t("onboarding.env.command.ownerOnly")}</span>}</ComputerOnly>
            {replace.isError ? <span role="alert">{t("onboarding.env.command.failed")}</span> : replace.data && replace.data.state !== "ours" ? <span role="alert">{replace.data.message ?? t("onboarding.env.command.failed")}</span> : null}
          </div>
        ) : null}
        {command.line ? <CommandOnly><Field control="code" id="env-command-line" label={t("onboarding.env.run")} value={command.line} hint={t("onboarding.env.command.lineHint")} /></CommandOnly> : null}
      </Card.Body>
    </Card>
  );
}

function DoctorCommand({ id, hint }: { id: string; hint: string }) {
  const { t } = useT();
  const { isDesktop } = useSession();
  return <><CommandOnly><Field control="code" id={id} label={t("onboarding.env.run")} value={isDesktop ? "~/.local/bin/crewhub doctor --report" : "crewhub doctor --report"} hint={hint} /></CommandOnly><CommandsOnComputer /></>;
}

function HostRows({ host, now }: { host: MachineToolsOut; now: number }) {
  const { t } = useT();
  const rows = hostRows(host).filter((r) => r.key !== "tailscale");
  const stale = isStale(host, now);
  const age = host.receivedAt ? formatAgo(t, host.receivedAt, { sentence: true, now }) : null;
  return (
    <section className="wizard-group" aria-labelledby={`env-${host.id}`} data-testid={`env-host-${host.id}`} data-stale={stale}>
      <div className="chip-row">
        <span className="sr-only" id={`env-${host.id}`}>{t("computers.this")}</span>
        {age ? <span className="subtle" data-testid="env-checked">{t("tools.checked", { age })}</span> : <span className="subtle">{t("tools.never")}</span>}
        {stale ? <Chip tone="warn" data-testid="env-stale">{t("tools.stale")}</Chip> : null}
      </div>
      {rows.length ? <ul className="list check-list" aria-label={t("tools.list")}>{rows.map((row) => <Row key={row.key} row={row} />)}</ul> : null}
    </section>
  );
}

export function EnvironmentStep(_props: StepBodyProps) {
  const { t } = useT();
  const tools = useTools(true);
  const { isAdmin, isOwner, isDesktop } = useSession();
  const command = useDesktopCommand(isDesktop && isAdmin);
  const unusual = command.data?.file === "ok" && (command.data.state === "dead_wrapper" || command.data.state === "foreign") ? command.data : null;
  const now = useNow();
  const qc = useQueryClient();
  const [again, setAgain] = useState(false);
  const own = useOwnActionVariant(); // "Check again" is the filled button while Continue is quiet
  /* A report changes the facts of the steps too: whenever the tools were read anew (the poll, an event) the wizard's state is read anew. */
  useEffect(() => {
    if (tools.dataUpdatedAt) void qc.invalidateQueries({ queryKey: onboardingKey });
  }, [tools.dataUpdatedAt, qc]);
  const here = thisComputer(tools.data).host;
  const reported = here !== null && !here.disabled && here.receivedAt !== null ? [here] : [];
  return (
    <div className="wizard-group" data-testid="step-body-tools">
      <p className="wizard-lead">{t("onboarding.env.text")}</p>
      {unusual ? <CommandNotice command={unusual} /> : null}
      {isDesktop && isOwner && reported.length > 0 ? <ClaudeInstallCard agentSoftwareReported={reported.some((h) => h.tools.some((x) => x.installed === true))} onChecked={() => void tools.refetch()} /> : null}
      {tools.isError ? (
        <Card variant="notice" state="attention" role="alert">
          <Card.Body>
            <p className="notice-text"><span className="notice-title">{t("onboarding.env.loadError")}</span></p>
            <div className="notice-actions"><Button size="sm" onClick={() => void tools.refetch()}>{t("onboarding.retry")}</Button></div>
          </Card.Body>
        </Card>
      ) : !tools.data ? (
        <p role="status">{t("common.loading")}</p>
      ) : reported.length === 0 ? (
        <>
          <Card variant="notice" role="status" data-testid="env-none">
            <Card.Body>
              <p className="notice-text">
                <span className="notice-title">{t("onboarding.env.none.title")}</span>
                <span className="notice-hint">{t("onboarding.env.none.text")}</span>
              </p>
            </Card.Body>
          </Card>
          <DoctorCommand id="env-doctor" hint={t("onboarding.env.runHint")} />
        </>
      ) : (
        <>
          {reported.map((h) => <HostRows key={h.id} host={h} now={now} />)}
          <div>
            <Button variant={own} expanded={again} aria-controls="env-again" onClick={() => { setAgain((v) => !v); void tools.refetch(); }}>{t("onboarding.env.again")}</Button>
          </div>
          {again ? <div id="env-again"><DoctorCommand id="env-doctor" hint={t("onboarding.env.runHint")} /></div> : null}
        </>
      )}
    </div>
  );
}
