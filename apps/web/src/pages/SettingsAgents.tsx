/* /settings/agents (admin): the read-only list of the agents (CL-233, CLI first); under /settings/agents/section/roles the role profiles and
   their model (CL-605); under /settings/agents/section/limits, the limits the server still reads (lane-watch and the CLI). */
import type { ReactNode } from "react";
import { useAgentsInventory } from "../api/agents";
import { type Inventory } from "../components/agents/AgentFacts";
import "../components/agents/agents.css";
import { AgentsLimits } from "../components/agents/AgentsLimitCards";
import { AgentsRoles } from "../components/agents/AgentsRoles";
import { AgentsInventory } from "../components/agents/AgentsInventory";
import { LoadError } from "../components/LoadError";
import AdminOnly from "../components/settings/AdminOnly";
import { useT } from "../i18n";
import { useSession } from "../state/session";
import { usePageLayout } from "../mobile/layout";
import { AgentsPhone } from "../mobile/pages/Agents";

function Page({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  const { t } = useT();
  return (
    <AdminOnly>
      <section data-testid={id} aria-label={label === "agents.inventory.page" ? t(label) : undefined}>{children}</section>
    </AdminOnly>
  );
}

/* The list waits for the inventory; the limits page does not read it. */
function WithInventory({ id, label, children }: { id: string; label: string; children: (data: Inventory) => ReactNode }) {
  const { t } = useT();
  const { isAdmin } = useSession();
  const inventory = useAgentsInventory(isAdmin);
  return (
    <Page id={id} label={label}>
      {inventory.isError ? <LoadError query={inventory} what={t("agents.inventory.loadError")} />
        : inventory.data ? children(inventory.data)
        : <p role="status">{t("common.loading")}</p>}
    </Page>
  );
}

export default function SettingsAgentsPage() {
  const phone = usePageLayout(); // CL-474: the phone list (src/mobile/pages/Agents.tsx), picked when the page opens
  return <WithInventory id="settings-agents" label="agents.inventory.page">{(data) => (phone ? <AgentsPhone data={data} /> : <AgentsInventory data={data} />)}</WithInventory>;
}
export function SettingsAgentsLimitsPage() {
  return <Page id="settings-agents-limits" label="settings.side.limits"><AgentsLimits /></Page>;
}
export function SettingsAgentsRolesPage() {
  return <Page id="settings-agents-roles" label="settings.side.roles"><AgentsRoles /></Page>;
}
