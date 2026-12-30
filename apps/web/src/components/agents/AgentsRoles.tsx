/* CL-605 (PR 2 of 4): Settings > Agents > Roles. Every role profile (a row of MODELS.md's roles table) with its program, model and effort, read from GET /api/agent-profiles in the export's own
   order (sort, key, variant): one Card per role, one block per variant (a role can hold a claude and a codex variant). A human admin changes a variant's model and effort with CL-604's form
   (ModelChangeForm) through the one write road, PUT /api/agent-profiles/<id>/model, which carries the revision the page read (a change meanwhile is refused as stale). A role whose program is
   none has nothing to change. The page says what a role is for: NEW starts only; a running lane keeps its own model. Primitives only (Card, Chip, Button, Field). */
import { useState } from "react";
import { ApiError, failureKey } from "../../api/client";
import { setProfileModelWrite, useAgentProfiles, useAgentWrite } from "../../api/agents";
import { startRefusal } from "../../api/desktopAssistant";
import { useModels } from "../../api/models";
import type { AgentProfileOut } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Icon } from "../Icon";
import { LoadError } from "../LoadError";
import { Button, Card, Chip } from "../primitives";
import type { Program } from "../settings/projects/leadFields";
import { useModelChoice } from "../settings/projects/useModelChoice";
import { ModelChangeForm } from "./ModelChangeForm";
import "./agents.css";

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="agent-fact"><dt className="hint">{label}</dt><dd>{children}</dd></div>;
}

/** The Change of one variant: the model list for its own program, its own model and effort as the start, and the revision it was read at. */
function RoleModel({ profile, kind }: { profile: AgentProfileOut; kind: Program }) {
  const { t } = useT();
  const control = useAgentWrite();
  const [open, setOpen] = useState(false);
  const models = useModels(open);
  /* As the lane form (CL-665): while the model list is unknown no effort chooser is offered and the role's OWN effort is sent; opencode takes none (sent as null).
     CL-968: a role without an effort gets the one the person chose, never one of the list. */
  const unknown = models === null, own = profile.effort ?? "";
  const choice = useModelChoice({
    models, programs: [kind], chosenOnly: true, noEffort: unknown && own ? own : "medium", efforts: (listed) => (unknown && own ? null : listed),
    start: { model: profile.model, effort: profile.effort ?? undefined },
  });
  const { modelId, effort, reset } = choice;
  const close = () => { setOpen(false); reset(); };
  const error = control.error;
  const refusal = error ? startRefusal(error) : null;
  const sentence = refusal !== null && "sentence" in refusal ? refusal.sentence
    : error instanceof ApiError && error.code === "request_stale" ? t("agents.roles.stale")
    : error ? t(failureKey(error, "agents.roles.error")) : null;
  return <>
    <Button size="sm" icon={<Icon name="bot" size="sm" />} aria-expanded={open} onClick={() => (open ? close() : setOpen(true))} data-testid="role-model-change">{t("agents.model.change")}</Button>
    {open ? (
      <ModelChangeForm choice={choice} ids={{ model: `role-model-${profile.id}`, effort: `role-effort-${profile.id}`, other: `role-model-id-${profile.id}` }} current={profile.model}
        testId="role-model-confirm" pending={control.isPending} onCancel={close}
        question={(model, eff) => t(eff ? "agents.roles.confirm" : "agents.roles.confirmNoEffort", { role: profile.label, kind, model, effort: eff })}
        onConfirm={() => { control.mutate(setProfileModelWrite(profile.id, { model: modelId, effort: effort === "" ? null : effort, revision: profile.revision }), { onSuccess: close }); }} />
    ) : null}
    {sentence ? <span role="alert" className="hint" data-testid="role-model-error">{sentence}</span> : null}
  </>;
}

function RoleCard({ variants }: { variants: AgentProfileOut[] }) {
  const { t } = useT();
  const { isAdmin } = useSession();
  const first = variants[0];
  return <Card as="section" aria-labelledby={`role-${first.key}`} data-testid="role-card" data-role={first.key}>
    <Card.Header title={first.label} titleId={`role-${first.key}`} />
    <Card.Body>
      {variants.map((p) => (
        <dl key={p.id} className="agent-facts-list" data-profile-id={p.id}>
          <Fact label={t("agents.roles.program")}>{p.kind ?? t("agents.roles.noProgram")}</Fact>
          {p.membersText ? <Fact label={t("agents.roles.who")}>{p.membersText}</Fact> : null}
          <Fact label={t("agents.pill.modelLabel")}><span className="agent-pills">
            <Chip className="agent-pill-model">{p.model}</Chip>
            <Chip>{p.effort ?? t("agents.roles.noEffort")}</Chip>
            {isAdmin && p.kind !== null ? <RoleModel profile={p} kind={p.kind} /> : null}
          </span></Fact>
          <Fact label={t("agents.roles.lanes")}>{String(p.lanes)}</Fact>
        </dl>
      ))}
    </Card.Body>
  </Card>;
}

export function AgentsRoles() {
  const { t } = useT();
  const { isAdmin } = useSession();
  const q = useAgentProfiles(isAdmin);
  if (q.isError) return <LoadError query={q} what={t("agents.roles.loadError")} />;
  if (!q.data) return <p role="status">{t("common.loading")}</p>;
  const byKey = new Map<string, AgentProfileOut[]>(); // one group per role key, in the server's order (sort, key, variant), as the export groups them
  for (const p of q.data.profiles) byKey.set(p.key, [...(byKey.get(p.key) ?? []), p]);
  const groups = [...byKey.values()];
  return <div className="agents-inventory agents-roles" data-testid="agents-roles">
    <Card as="section" aria-labelledby="roles-title">
      <Card.Header title={t("agents.roles.title")} titleId="roles-title" />
      <Card.Body>
        <p className="subtle">{t("agents.roles.explanation")}</p>
        <p className="subtle">{t("agents.roles.export")}</p>
        {groups.length === 0 ? <p data-testid="roles-empty">{t("agents.roles.empty")}</p> : null}
      </Card.Body>
    </Card>
    {groups.map((g) => <RoleCard key={g[0].key} variants={g} />)}
  </div>;
}
