/* CL-347: the Tailscale step in the DESKTOP app. The checkout's blocks (env file, compose) do not apply here and are not shown. What it says: what sharing gives and costs, that it is
   optional, and (only behind "Show me how") the commands for the app. The one thing the app does itself is to allow the Tailscale name the owner pastes (PUT /api/desktop/sharing);
   it never runs `tailscale` and never offers Funnel. */
import { useState, type ReactNode } from "react";
import { ApiError } from "../../api/client";
import { useDesktopSharing, useSetDesktopSharing } from "../../api/desktop";
import { useTools } from "../../api/tools";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Row } from "../tools/HostCard";
import { hostRows } from "../tools/toolsModel";
import { thisComputer } from "../tools/computersModel";
import { Button, Card, Field } from "../primitives";
import { CommandOnly, CommandsOnComputer, ComputerOnly } from "../../mobile/flow";
import { desktopTailscaleCommands, isShareHost, normalizeAddress, TAILSCALE_DOC } from "./sharingRules";
import { Notice } from "../Notice";
import "./onboarding.css";

/* CL-610.11: when the sharing state could not be loaded the step says so in ONE block with "Try again" (the shared notice, components/Notice: the kit's `.empty`,
   nothing phone-only in it), and the on/off line is left out: it is not known. */
function SharingFailed({ onRetry }: { onRetry: () => void }) {
  const { t } = useT();
  return <Notice title={t("onboarding.tsd.loadError.title")} text={t("onboarding.tsd.loadError")} way={{ label: t("board.retry"), onClick: onRetry }} testId="ts-sharing-error" />;
}

function SharingLine({ known, on, children }: { known: boolean; on: boolean; children: ReactNode }) {
  if (!known) return null;
  return (
    <p className="wizard-lead" data-testid="ts-sharing" data-state={on ? "on" : "off"}>
      <strong>{children}</strong>
    </p>
  );
}

/** `service`: the same flow on a crewhub SERVICE install (CL-729): the words that name "this Mac", "the app" or "the window" are the service's own (onboarding.tss.*); nothing else differs. */
export function TailscaleDesktop({ service = false }: { service?: boolean }) {
  const { t } = useT();
  const { isOwner } = useSession();
  const tools = useTools(true);
  const sharing = useDesktopSharing(isOwner); // the read is the owner's (CL-347, outside review P2)
  const set = useSetDesktopSharing();
  const [typed, setTyped] = useState("");
  const [refused, setRefused] = useState<string | null>(null);
  const here = thisComputer(tools.data).host; // CL-768: this computer's report only
  const hosts = here !== null && !here.disabled && here.receivedAt !== null ? [here] : [];
  const rows = hosts.flatMap((h) => hostRows(h).filter((r) => r.key === "tailscale").map((row) => ({ host: h, row })));
  const sharingPort = sharing.data?.port ?? null; // the app's second, sharing-only port: Serve points there and nowhere else
  const cmd = sharingPort === null ? null : desktopTailscaleCommands(sharingPort);
  const address = normalizeAddress(typed);
  const on = sharing.data?.active === true ? sharing.data.host : null;
  const change = (host: string | null) => {
    setRefused(null);
    set.mutate(host, {
      onSuccess: () => setTyped(""),
      onError: (error) => setRefused(error instanceof ApiError && error.status === 409 ? t("onboarding.tsd.needAccount") : t("onboarding.tsd.invalid")),
    });
  };
  return (
    <div className="wizard-group" data-testid="step-body-tailscale" data-variant={service ? "service" : "desktop"}>
      <p className="wizard-lead">{t(service ? "onboarding.tss.what" : "onboarding.tsd.what")}</p>
      <Card variant="notice" data-testid="ts-notice">
        <Card.Body className="tsd-facts">
          <p className="notice-text">
            <span className="notice-title">{t("onboarding.tsd.gives.title")}</span>
            <span className="notice-hint">{t("onboarding.tsd.gives.text")}</span>
          </p>
          <p className="notice-text">
            <span className="notice-title">{t("onboarding.tsd.costs.title")}</span>
            <span className="notice-hint">{t(service ? "onboarding.tss.costs.awake" : "onboarding.tsd.costs.awake")}</span>
            <span className="notice-hint">{t(service ? "onboarding.tss.costs.tailnet" : "onboarding.tsd.costs.tailnet")}</span>
            <span className="notice-hint">{t("onboarding.tsd.costs.pacing")}</span>
            <span className="notice-hint">{t("onboarding.tsd.costs.funnel")}</span>
          </p>
          <p className="notice-text">
            <span className="notice-title">{t("onboarding.tsd.optional.title")}</span>
            <span className="notice-hint">{t("onboarding.tsd.optional")}</span>
          </p>
        </Card.Body>
      </Card>
      {isOwner && sharing.isError ? <SharingFailed onRetry={() => void sharing.refetch()} /> : null}
      {isOwner ? (
        <SharingLine known={!sharing.isError} on={Boolean(on)}>{on ? t("onboarding.tsd.on", { host: on }) : t("onboarding.tsd.off")}</SharingLine>
      ) : null}
      {on && isOwner ? <ComputerOnly><div><Button variant="default" onClick={() => change(null)} disabled={set.isPending}>{t("onboarding.tsd.stop")}</Button></div></ComputerOnly> : null}
      {!isOwner ? <p className="subtle">{t("onboarding.tsd.ownerOnly")}</p> : null}
      <Card variant="accordion" data-testid="ts-how">
        <Card.Summary>{t("onboarding.tsd.how")}</Card.Summary>
        <Card.Body>
          <div className="wizard-group">
            {tools.data && rows.length > 0 ? (
              <div className="wizard-group" data-testid="ts-status">
                {rows.map(({ host, row }) => (
                  <section key={host.id} aria-label={t("onboarding.ts.status")}>
                    <ul className="list check-list"><Row row={row} /></ul>
                  </section>
                ))}
              </div>
            ) : null}
            <p className="wizard-lead"><strong>{t(service ? "onboarding.tss.step1.title" : "onboarding.tsd.step1.title")}</strong> {t("onboarding.tsd.step1.text")}</p>
            <p className="wizard-lead"><strong>{t(service ? "onboarding.tss.step2.title" : "onboarding.tsd.step2.title")}</strong> {t(service ? "onboarding.tss.step2.text" : "onboarding.tsd.step2.text", { port: sharingPort ?? "?" })}</p>
            {cmd ? <CommandOnly><Field control="code" id="ts-serve" label={t("onboarding.tsd.step2.label")} value={cmd.serve} hint={t(service ? "onboarding.tss.step2.hint" : "onboarding.tsd.step2.hint")} /></CommandOnly> : <p role="status">{isOwner ? t("common.loading") : t("onboarding.tsd.ownerOnly")}</p>}
            {service ? null : <p className="hint">{t("onboarding.tsd.step2.macApp")}</p>}
            <p className="wizard-lead"><strong>{t("onboarding.tsd.step3.title")}</strong> {t(service ? "onboarding.tss.step3.text" : "onboarding.tsd.step3.text")}</p>
            {isOwner ? (
              <div className="wizard-group">
                <Field
                  id="ts-address"
                  label={t("onboarding.tsd.address")}
                  value={typed}
                  onChange={(e) => setTyped(e.target.value)}
                  placeholder="machine.tailnet.ts.net"
                  autoComplete="off"
                  spellCheck={false}
                  hint={t("onboarding.tsd.address.hint")}
                  error={typed !== "" && !isShareHost(address) ? t("onboarding.tsd.address.bad") : refused ?? undefined}
                />
                <ComputerOnly><div><Button onClick={() => change(address)} disabled={!isShareHost(address) || set.isPending}>{t("onboarding.tsd.allow")}</Button></div></ComputerOnly>
              </div>
            ) : null}
            {cmd ? <CommandOnly><Field control="code" id="ts-verify" label={t("onboarding.ts.verify")} value={cmd.verify} hint={t("onboarding.tsd.verify.hint")} /></CommandOnly> : null}
            {cmd ? <CommandOnly><Field control="code" id="ts-off" label={t("onboarding.ts.undo")} value={cmd.off} hint={t("onboarding.tsd.undo.hint")} /></CommandOnly> : null}
            <CommandsOnComputer />
            <div><Button variant="link" href={TAILSCALE_DOC} target="_blank" rel="noreferrer noopener">{t("onboarding.ts.vendor")}</Button></div>
          </div>
        </Card.Body>
      </Card>
    </div>
  );
}
