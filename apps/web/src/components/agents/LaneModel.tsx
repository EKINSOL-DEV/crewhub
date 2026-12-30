/* CL-604: the lane's model and effort and, for the owner only and on a claude lane, the narrow change of them (`PUT /api/agents/<name>/lane/model`: nothing else of the lane) behind a confirm, the same
   flow as the permission mode. The model is picked from the list the programs report (GET /api/models: a help, never a whitelist) or typed as a free id (the start road's own shape check); the
   effort from what the model takes. It is used from the lane's next start or restart; a running window is never touched, and the page says so. Primitives only (Button, Field); the form itself is
   ModelChangeForm, shared with the roles of Settings > Agents (CL-605). */
import { useState } from "react";
import { setLaneModelWrite, useAgentWrite } from "../../api/agents";
import { ApiError, failureKey } from "../../api/client";
import { useModels } from "../../api/models";
import type { AgentDetailOut, LaneOut } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Icon } from "../Icon";
import { Button } from "../primitives";
import { startRefusal } from "../../api/desktopAssistant";
import { laneErrorKey } from "./LaneAccount";
import { ModelChangeForm } from "./ModelChangeForm";
import { useModelChoice } from "../settings/projects/useModelChoice";

export function LaneModel({ lane, agent }: { lane: LaneOut; agent: AgentDetailOut | undefined }) {
  const { t } = useT();
  const { isOwner } = useSession();
  const control = useAgentWrite();
  const models = useModels(isOwner && lane.kind === "claude");
  const [opened, setOpened] = useState<number | null>(null); // CL-954: the lane's revision when the form was opened; the page reads the lane again under an open form
  const open = opened !== null;
  const current = lane.desired.model ?? "";
  /* CL-665 (PR 5): the same rules as "Start my assistant" (the hook), this lane's own model and effort as the start (kept while listed / offered). The efforts are the model's own (the server's
     `models.check_effort` for a claude model, no longer narrowed to low/medium/high). While the model list is UNKNOWN (loading or failed) no effort chooser is offered and the lane's OWN effort is sent
     (it holds none: the person chooses one, the server judges it): never a value this form picked from a list it does not have. A listed model without an effort list sends `medium`.
     CL-968: a lane without a model or an effort of its own says so, and gets only what the person chose (`chosenOnly`). */
  const unknown = models === null, own = lane.desired.effort ?? "";
  const choice = useModelChoice({
    models, programs: ["claude"], chosenOnly: true, noEffort: unknown && own ? own : "medium", efforts: (listed) => (unknown && own ? null : listed),
    start: { model: current, effort: lane.desired.effort ?? undefined },
  });
  const { modelId, effort: wanted, reset } = choice;
  if (lane.kind !== "claude" || !isOwner || agent == null) return null;
  const refusal = control.error ? startRefusal(control.error) : null;
  const refusalSentence = refusal !== null && "sentence" in refusal ? refusal.sentence : null; // the server's own words for a refused effort; every other error keeps the general line
  const close = () => { setOpened(null); reset(); };
  const onError = (e: unknown) => { if (e instanceof ApiError && e.code === "request_stale") close(); }; // somebody else changed it: the next try starts from what the page shows now
  return (
    <>
      <Button size="sm" icon={<Icon name="bot" size="sm" />} aria-expanded={open} onClick={() => (open ? close() : setOpened(lane.revision))} data-testid="model-change">{t("agents.model.change")}</Button>
      {open ? (
        <ModelChangeForm choice={choice} ids={{ model: `lane-model-${lane.id}`, effort: `lane-effort-${lane.id}`, other: `lane-model-id-${lane.id}` }} current={current}
          question={(model, effort) => t("agents.model.confirm", { name: agent.id, model, effort })} pending={control.isPending}
          onConfirm={() => { control.mutate(setLaneModelWrite(agent.id, { model: modelId, effort: wanted, revision: opened }), { onSuccess: close, onError }); }} onCancel={close} />
      ) : null}
      <span className="hint" data-testid="model-used">{t("agents.model.used")}</span>
      {control.error ? <span role="alert" className="hint" data-testid="model-error">{refusalSentence ?? t(laneErrorKey(control.error, failureKey(control.error, "agents.model.error")))}</span> : null}
    </>
  );
}
