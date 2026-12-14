/* /settings/features (admin): the installation's general feature switches, owner-only to change (CL-73).
   The transition switches are gone (CL-70). The agent limits moved to Settings → Agents (CL-118). */
import { FeatureSwitches } from "../components/agents/FeatureSwitches";
import AdminOnly from "../components/settings/AdminOnly";
import { usePageLayout } from "../mobile/layout";
import { PhoneFlow } from "../mobile/flow";

export default function SettingsFeaturesPage() {
  const phone = usePageLayout(); // CL-474: on a phone a switch that sends something to a computer shows its state only
  return (
    <AdminOnly>
      <div data-testid="settings-features">
        <PhoneFlow value={phone}><FeatureSwitches /></PhoneFlow>
      </div>
    </AdminOnly>
  );
}
