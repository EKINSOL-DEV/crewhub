/* The shared pieces of the machine report rows (the O4 `chip-check` and `check-row` compositions): a tool row, the page clock, the
   age text and the fix texts by name. The page itself is Settings → Computers (ComputerCards.tsx, CL-459); the setup step uses `Row`. */
import { usePhoneFlow } from "../../mobile/flow";
import { useEffect, useState } from "react";
import { useT } from "../../i18n";
import { Button, Chip } from "../primitives";
import { type ToolRow } from "./toolsModel";
import "./tools.css";
import { formatAgo } from "../../lib/time";

/** The page's clock: re-renders every `ms` so an age keeps growing between two polls. */
export function useNow(ms = 30_000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(id);
  }, [ms]);
  return now;
}

export function useAgo() {
  const { t } = useT();
  return (iso: string, now: number) => formatAgo(t, iso, { sentence: true, now });
}

/* The texts by name, as plain keys: the i18n test scans literal t("…") calls only, so `HostCard.test.ts` checks that every key
   below has an English string. */
export const REASONS: Record<string, string> = {
  timeout: "tools.reason.timeout", unparsable: "tools.reason.unparsable", too_large: "tools.reason.too_large", unresolved: "tools.reason.unresolved",
};
export const STATES: Record<string, string> = {
  ok: "tools.state.ok", installed: "tools.state.installed", missing: "tools.state.missing", signin: "tools.state.signin", unknown: "tools.state.unknown",
};
export const FIXES: Record<string, string> = {
  "herdr.missing": "tools.fix.herdr.missing",
  "claude.missing": "tools.fix.claude.missing", "claude.signin": "tools.fix.claude.signin",
  "codex.missing": "tools.fix.codex.missing", "codex.signin": "tools.fix.codex.signin",
  "opencode.missing": "tools.fix.opencode.missing", "opencode.signin": "tools.fix.opencode.signin",
  "docker.missing": "tools.fix.docker.missing", "tailscale.missing": "tools.fix.tailscale.missing",
};

function reasonText(t: ReturnType<typeof useT>["t"], reason: string): string {
  if (/^exit_\d+$/.test(reason)) return t("tools.reason.exit", { code: reason.slice(5) });
  return t(REASONS[reason] ?? "tools.reason.none");
}

export function Row({ row }: { row: ToolRow }) {
  const { t } = useT();
  const phone = usePhoneFlow(); // CL-474: the fix lines of a tool are shell commands; a phone shows the state only (the computer's own screen has the commands)
  const software = row.fix === "herdr" || row.fix === "docker" || row.fix === "tailscale";
  const label = row.known ? t(row.name) : row.name;
  const stateLabel = t(STATES[row.state === "ok" && software ? "installed" : row.state]!);
  const fixKey = row.fix ? FIXES[`${row.fix}.${row.state}`] : undefined;
  const fix = row.state === "unknown" ? t("tools.fix.unknown", { reason: reasonText(t, row.reason ?? "none") }) : fixKey ? t(fixKey) : null;
  const detail = row.detail?.kind === "sessions" ? t("tools.detail.sessions", { total: row.detail.total, running: row.detail.running })
    : row.detail?.kind === "providers" ? t("tools.detail.providers", { names: row.detail.names.join(", ") })
    : row.detail?.kind === "serving" ? t("tools.detail.serving") : null;
  return <li data-testid={`tool-${row.key}`} data-state={row.state}>
    <div className="check-row">
      <span className="check-name">{label}{row.profile ? <small>{t("tools.profile", { name: row.profile })}</small> : null}{fix && !phone ? <small>{fix}</small> : null}</span>
      <Chip.Check state={row.state} meta={row.version ?? undefined}>{stateLabel}</Chip.Check>
      <span className="check-meta">{[row.authMethod, detail].filter(Boolean).join(" · ")}</span>
      {row.state !== "ok" && row.vendor ? <Button variant="link" size="sm" href={row.vendor} target="_blank" rel="noreferrer noopener" aria-label={t("tools.vendor.for", { tool: label })}>{t("tools.vendor")}</Button> : <span />}
    </div>
  </li>;
}
