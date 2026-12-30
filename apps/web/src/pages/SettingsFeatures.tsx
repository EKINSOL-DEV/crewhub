/* /settings/features (admin): the installation's general feature switches, owner-only to change (CL-73).
   The transition switches are gone (CL-70). The agent limits moved to Settings → Agents (CL-118). */
import { FeatureSwitches } from "../components/agents/FeatureSwitches";
import PermissionPreview from "./PermissionPreview";
import { useSession } from "../state/session";
import { BuiltinPlugins, HandOver, WhoDecides } from "../components/settings/BuiltinPlugins";
import { RolesOff } from "../components/settings/RolesOff";
import { RolesOn } from "../components/settings/RolesOn";
import { RoleCounts } from "../components/settings/RoleCounts";
import { JournalDays } from "../components/settings/JournalDays";
import AdminOnly from "../components/settings/AdminOnly";
import { usePageLayout } from "../mobile/layout";
import { PhoneFlow } from "../mobile/flow";

export default function SettingsFeaturesPage() {
  const { isOwner, principal, status, error } = useSession();
  const phone = usePageLayout(); // CL-474: on a phone a switch that sends something to a computer shows its state only
  return (
    <AdminOnly>
      <div data-testid="settings-features">
        <PhoneFlow value={phone}>
          <HandOver />
          {isOwner && <RolesOff />}
          {isOwner && <RolesOn />}
          <RoleCounts />
          <FeatureSwitches />
          <BuiltinPlugins />
          <WhoDecides />
          {status === "authed" && isOwner && principal && !principal.restricted && !error &&
            <PermissionPreview key={principal.id} />}
          <JournalDays />
        </PhoneFlow>
      </div>
    </AdminOnly>
  );
}
