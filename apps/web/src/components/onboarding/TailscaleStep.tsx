/* The wizard's Tailscale step (CL-43 O9b, PLAN-onboarding §2.5, R22): INSTRUCTIONS ONLY. It says what Tailscale is for, whether the machine
   reported Tailscale installed and serving (the same row as Settings → Tools), and the commands as text with copy buttons, in the order
   that keeps exposure last: the allowed hosts and origins in the env file, recreate the api container, then `tailscale serve`. Nothing here
   runs, writes or changes anything: no request but the tools read, no mutation. The step shows whatever the flags are. */
import { useDesktopSharing } from "../../api/desktop";
import { useTools } from "../../api/tools";
import { useT } from "../../i18n";
import { Row } from "../tools/HostCard";
import { hostRows } from "../tools/toolsModel";
import { thisComputer } from "../tools/computersModel";
import { Button, Card, Field } from "../primitives";
import { useSession } from "../../state/session";
import { TailscaleDesktop } from "./TailscaleDesktop";
import { loopbackPort, TAILSCALE_DOC } from "./sharingRules";
export { loopbackPort, TAILSCALE_DOC };
import { CommandOnly, CommandsOnComputer } from "../../mobile/flow";
import type { StepBodyProps } from "./steps";

const NAME = "<machine>.<tailnet>.ts.net"; // what `tailscale status` shows for this machine; the person replaces it
const ENV_FILE = "~/.config/crewhub-loops/env"; // XC/env of a standard install
const DATA = "~/.local/share/crewhub-loops/current"; // XD/current: the release in use
const OVERRIDE = "~/.config/crewhub-loops/compose.install.yaml"; // XC/compose.install.yaml: the install's label file
const IMAGES = "~/.local/state/crewhub-loops/run/images-$T.yaml"; // XS/run/images-<tag>.yaml: the images of the release in use (never `:latest`)

/** The system of the machine crewhub runs on, from its host report (`os`: both reporters write `platform.system().lower()`): a Mac says "darwin", Linux "linux";
    anything else, no report, or reports that disagree is "unknown" (the step then shows both sets, labelled). */
export type TailscaleSystem = "mac" | "linux" | "unknown";
export function tailscaleSystem(oses: (string | null)[]): TailscaleSystem {
  const known = new Set(oses);
  if (known.size !== 1) return "unknown";
  const [os] = [...known];
  return os === "darwin" ? "mac" : os === "linux" ? "linux" : "unknown";
}

/** The commands for the web port crewhub listens on, as plain text. `port` is null when this page was not opened on the loopback address
    (it is then the https name itself, which says nothing about the port): `<port>` stands in, and the hint says where to read it. The
    recreate command is the compose call the retired container install's host CLI made (its `compose_argv`, deleted by CL-672): the
    install's project, its env file, its release, and the install label file. */
export function tailscaleCommands(port: string | null) {
  const p = port ?? "<port>";
  return {
    env: `CHL_ALLOWED_HOSTS=127.0.0.1,localhost,api,${NAME}\nCHL_ALLOWED_ORIGINS=http://127.0.0.1:${p},http://localhost:${p},https://${NAME}\nCHL_PUBLIC_URL=https://${NAME}\nCHL_COOKIE_SECURE=auto`,
    recreate: `P=$(sed -n 's/^CHL_COMPOSE_PROJECT=//p' ${ENV_FILE})\nT=$(basename "$(readlink ${DATA})")\ndocker --context default compose -p "$P" --env-file ${ENV_FILE} --project-directory ${DATA} -f ${DATA}/compose.yaml -f ${DATA}/compose.local.yaml -f ${OVERRIDE} -f ${IMAGES} up -d api`,
    serve: `tailscale serve --bg --https=443 http://127.0.0.1:${p}`,
    verify: "tailscale serve status",
    off: "tailscale serve --https=443 off",
  };
}

function Command({ id, label, value, hint }: { id: string; label: string; value: string; hint?: string }) {
  return <CommandOnly><Field control="code" id={id} label={label} value={value} hint={hint} /></CommandOnly>;
}

/** The desktop app has its own step (CL-347): the checkout's env file and compose blocks below do not apply to it. */
export function TailscaleStep(props: StepBodyProps) {
  const { isDesktop, isOwner } = useSession();
  return isDesktop ? <TailscaleDesktop /> : <TailscaleByServer {...props} isOwner={isOwner} />;
}

/** CL-729: a server that serves the sharing page (`GET /api/desktop/sharing`, mounted by the server itself: the app, and a crewhub SERVICE install) gets the paste flow, with the service's own words; a server
    that answers 404 (the container install) gets the checklist below, as before. Only the owner asks (the route is the owner's; anyone else never sends the request), and a refusal, a network error or any other
    answer falls back to the checklist, never to an empty step. One request per visit: the query is the same one the paste flow reads. */
function TailscaleByServer(props: StepBodyProps & { isOwner: boolean }) {
  const { t } = useT();
  const probe = useDesktopSharing(props.isOwner);
  if (props.isOwner && probe.isLoading) return <p role="status" data-testid="step-body-tailscale">{t("common.loading")}</p>;
  return probe.data ? <TailscaleDesktop service /> : <TailscaleChecklist {...props} />;
}

function TailscaleChecklist(_props: StepBodyProps) {
  const { t } = useT();
  const tools = useTools(true);
  /* The commands are for the machine crewhub runs on: its own report (CL-768: crewhub works with one computer); its system picks the Mac or the Linux commands. */
  const here = thisComputer(tools.data).host;
  const hosts = here !== null && !here.disabled && here.receivedAt !== null ? [here] : [];
  const rows = hosts.flatMap((h) => hostRows(h).filter((r) => r.key === "tailscale").map((row) => ({ host: h, row })));
  const port = loopbackPort(window.location);
  const cmd = tailscaleCommands(port);
  const system = tailscaleSystem(hosts.map((h) => h.os));
  return (
    <div className="wizard-group" data-testid="step-body-tailscale">
      <p className="wizard-lead">{t("onboarding.ts.what")}</p>
      <Card variant="notice" data-testid="ts-notice">
        <Card.Body>
          <p className="notice-text">
            <span className="notice-title">{t("onboarding.ts.nothing.title")}</span>
            <span className="notice-hint">{t("onboarding.ts.nothing.text")}</span>
            <span className="notice-hint">{t("onboarding.ts.scope")}</span>
          </p>
        </Card.Body>
      </Card>
      {tools.isError ? (
        <p role="alert">{t("onboarding.env.loadError")}</p>
      ) : !tools.data ? (
        <p role="status">{t("common.loading")}</p>
      ) : rows.length === 0 ? (
        <p className="subtle" data-testid="ts-unread">{t("onboarding.ts.unread")}</p>
      ) : (
        <div className="wizard-group" data-testid="ts-status">
          {rows.map(({ host, row }) => (
            <section key={host.id} aria-label={t("onboarding.ts.status")}>
              <ul className="list check-list"><Row row={row} /></ul>
            </section>
          ))}
        </div>
      )}
      {tools.data ? <p className="subtle" data-testid="ts-system" data-system={system}>{system === "unknown" ? t("onboarding.ts.system.unknown") : t("onboarding.ts.system.known", { system: t(system === "mac" ? "onboarding.ts.system.macName" : "onboarding.ts.system.linuxName") })}</p> : null}
      <CommandsOnComputer />
      <CommandOnly><div className="wizard-group" role="group" aria-label={t("onboarding.ts.commands")}>
        <section className="wizard-group" aria-labelledby="ts-h1">
          <p className="wizard-lead" id="ts-h1"><strong>{t("onboarding.ts.step1.title")}</strong> {t("onboarding.ts.step1.text")}</p>
          <Command id="ts-env" label={t("onboarding.ts.step1.label", { file: ENV_FILE })} value={cmd.env} hint={t(port ? "onboarding.ts.step1.hint" : "onboarding.ts.step1.hintPort")} />
        </section>
        <section className="wizard-group" aria-labelledby="ts-h2">
          <p className="wizard-lead" id="ts-h2"><strong>{t("onboarding.ts.step2.title")}</strong> {t("onboarding.ts.step2.text")}</p>
          {system !== "mac" ? <Command id="ts-recreate" label={system === "linux" ? t("onboarding.ts.step2.label") : t("onboarding.ts.step2.labelOn", { system: t("onboarding.ts.system.linux") })} value={cmd.recreate} hint={t("onboarding.ts.step2.hint")} /> : null}
        </section>
        <section className="wizard-group" aria-labelledby="ts-h3">
          <p className="wizard-lead" id="ts-h3"><strong>{t("onboarding.ts.step3.title")}</strong> {t("onboarding.ts.step3.text")}</p>
          <Command id="ts-serve" label={t("onboarding.ts.step3.label")} value={cmd.serve} hint={t("onboarding.ts.step3.hint")} />
        </section>
      </div></CommandOnly>
      <Command id="ts-verify" label={t("onboarding.ts.verify")} value={cmd.verify} hint={t("onboarding.ts.verify.hint")} />
      <Command id="ts-off" label={t("onboarding.ts.undo")} value={cmd.off} hint={t("onboarding.ts.undo.hint")} />
      <p className="subtle">{t("onboarding.ts.docs")}</p>
      <div><Button variant="link" href={TAILSCALE_DOC} target="_blank" rel="noreferrer noopener">{t("onboarding.ts.vendor")}</Button></div>
    </div>
  );
}
