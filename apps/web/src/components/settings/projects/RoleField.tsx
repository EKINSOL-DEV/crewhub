/* CL-605 (PR 4): the "Role" select of the new-lead forms (NewLead, WebLead). A composition of the Field primitive, no class of its own. It lists the roles (MODELS.md's roles table,
   GET /api/agent-profiles, an admin's read) that have a variant for the form's program; "No role" is the first choice and the form always starts there (R1). Choosing a role hands the
   form that variant (its model and effort become the form's start; they stay editable). With no role for the program (every install without a roles table) the field is not shown. */
import { useAgentProfiles } from "../../../api/agents";
import type { AgentProfileOut } from "../../../api/types";
import { useT } from "../../../i18n";
import { useSession } from "../../../state/session";
import { Field } from "../../primitives";

/** The role variants for `kind`, in the export's order (an admin's read; nothing for anyone else). */
export function useRolesFor(kind: string): AgentProfileOut[] {
  const { isAdmin } = useSession();
  const profiles = useAgentProfiles(isAdmin).data?.profiles ?? [];
  return profiles.filter((p) => p.kind !== null && p.kind === kind);
}

export function RoleField({ id, roles, value, onPick, disabled }: {
  id: string; roles: AgentProfileOut[]; value: AgentProfileOut | null; onPick: (role: AgentProfileOut | null) => void; disabled?: boolean;
}) {
  const { t } = useT();
  if (roles.length === 0) return null;
  return (
    <Field control="select" id={id} label={t("newlead.role")} value={value?.id ?? ""} disabled={disabled} hint={t("newlead.role.hint")}
      onChange={(e) => onPick(roles.find((r) => r.id === e.target.value) ?? null)}>
      <option value="">{t("newlead.role.none")}</option>
      {roles.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
    </Field>
  );
}

/** Whether the form still holds the role's own model and effort (then a hand-off names the role, not the model). */
export const stillTheRole = (role: AgentProfileOut | null, model: string, effort: string): role is AgentProfileOut =>
  role !== null && model === role.model && (role.effort === null || effort === role.effort);
