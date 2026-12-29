/* CL-314: what an external bot that writes may do, on its page (Settings > Agents > one agent): the agents it may wake and how many comments and new
   tickets it may write in an hour. Every change sends the whole list and the number with the agent's revision. The owner gives, every admin may take
   away: the server checks both, so the page only leaves out what it would refuse. */
import { useState } from "react";
import { accessStays } from "../../api/client";
import { setExternalLimitsWrite, useAgentWrite } from "../../api/agents";
import { isLiveLead, type AgentDetailOut } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Icon } from "../Icon";
import { Button, Card, Chip, Field, Menu } from "../primitives";
import { parseLimit } from "./limits";
import "./agents.css";

const MAX_PER_HOUR = 120; // the server's own number (`domain/external_limits.py`), which checks it again

export function ExternalLimits({ agent, agents }: { agent: AgentDetailOut; agents: AgentDetailOut[] }) {
  const { t } = useT();
  const { isOwner } = useSession();
  const control = useAgentWrite();
  const [draft, setDraft] = useState<{ revision: number | null | undefined; text: string } | null>(null); // a change by somebody else starts the field again
  const limits = agent.externalLimits;
  if (!limits) return null;
  const text = draft && draft.revision === agent.revision ? draft.text : String(limits.perHour);
  const wanted = parseLimit(text, isOwner ? MAX_PER_HOUR : limits.perHour, 1);
  const good = typeof wanted === "number";
  const busy = control.isPending || agent.revision == null;
  const save = (perHour: number, wakes: string[]) => { if (agent.revision != null) control.mutate(setExternalLimitsWrite(agent.id, { perHour, wakes, revision: agent.revision })); };
  const nameOf = (id: string) => agents.find((a) => a.id === id)?.displayName ?? id;
  const addable = agents.filter((a) => isLiveLead(a) && !a.viewer && a.id !== agent.id && !limits.wakes.includes(a.id));
  return (
    <Card as="section" aria-labelledby="external-limits-title" data-testid="external-limits">
      <Card.Header title={t("agents.limits.title")} titleId="external-limits-title" />
      <Card.Body className="stack">
        <Field control="custom" group labelId="external-wakes" label={t("agents.limits.wakes")}>
          <div className="chip-row">
            {limits.wakes.map((id) => (
              <span className="cluster" key={id}>
                <Chip>{nameOf(id)}</Chip>
                <Button variant="ghost" size="sm" iconOnly icon={<Icon name="x" size="sm" />} aria-label={t("agents.limits.remove", { name: nameOf(id) })} disabled={busy} onClick={() => save(limits.perHour, limits.wakes.filter((w) => w !== id))} />
              </span>
            ))}
            {limits.wakes.length === 0 ? <span className="subtle">{t("agents.limits.nobody")}</span> : null}
          </div>
          <p className="hint">{t("agents.limits.wakesHint")}</p>
        </Field>
        {isOwner && addable.length > 0 ? (
          <Menu name={t("agents.limits.add")} trigger={{ label: t("agents.limits.add"), icon: <Icon name="plus" size="sm" /> }}
            items={addable.map((a) => ({ label: a.displayName, disabled: busy, onSelect: () => save(limits.perHour, [...limits.wakes, a.id]) }))} />
        ) : null}
        {isOwner && addable.length === 0 ? <p className="hint">{t("agents.limits.noneLeft")}</p> : null}
        <div className="form-row">
          <Field label={t("agents.limits.perHour")} type="text" inputMode="numeric" autoComplete="off" value={text} disabled={busy} hint={t("agents.limits.perHourHint")}
            error={good ? undefined : t("agents.limits.invalid", { min: 1, max: isOwner ? MAX_PER_HOUR : limits.perHour })} onChange={(e) => setDraft({ revision: agent.revision, text: e.target.value })} />
          <div className="form-row-action">
            <Button variant="primary" disabled={busy || !good || wanted === limits.perHour} onClick={() => { if (typeof wanted === "number") save(wanted, limits.wakes); }}>{t("common.save")}</Button>
          </div>
        </div>
        {isOwner ? null : <p className="hint">{t("agents.limits.ownerGives")}</p>}
        {control.error ? <p role="alert">{accessStays(control.error) ?? t("agents.controls.error")}</p> : null}
      </Card.Body>
    </Card>
  );
}
