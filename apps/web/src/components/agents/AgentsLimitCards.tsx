/* CL-118: Settings → Agents holds the agent limits in one place: Simultaneous agents (the CL-88 card, moved here from Features),
   builders per lead, and the slots of the machine's two gate semaphores. All three are global features of the CL-88 store: the owner
   changes them (revision CAS), everyone else sees them read only. Made of the same primitives and the same editor as CL-88. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "../../api/client";
import { globalFeatureKey as featureKey, globalFeatureQuery, putGlobalFeature } from "../../api/features";
import type { FeatureOut, GlobalFeatureKey, PutGlobalFeatureRequest } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { LoadError } from "../LoadError";
import { Card } from "../primitives";
import { useToast } from "../Toast";
import { AgentLimitCard, LimitEditor } from "./AgentLimits";
import "./agents.css";

/** One global int feature: its state, and the owner's save (a conflict or a refusal is shown by the editor). */
function useGlobalInt(key: GlobalFeatureKey, savedMessage: (value: FeatureOut["value"]) => string) {
  const { toast } = useToast();
  const qc = useQueryClient();
  const feature = useQuery(globalFeatureQuery(key)); // null: an older installation has no such setting
  const save = useMutation({
    mutationFn: (body: PutGlobalFeatureRequest) => putGlobalFeature(key, body),
    onSuccess: ({ feature: saved }) => {
      qc.setQueryData(featureKey(key), saved);
      toast(savedMessage(saved.value));
    },
    onError: () => { void qc.invalidateQueries({ queryKey: featureKey(key) }); },
  });
  return { feature, save };
}

function useSaveError(error: unknown): string | undefined {
  const { t } = useT();
  if (!error) return undefined;
  const code = error instanceof ApiError ? error.code : null;
  return t(code === "version_conflict" ? "agents.features.conflict" : code === "owner_only" ? "agents.features.ownerOnly" : "agents.features.failed");
}

/** Builders per lead: the number a lead reads (`crewhub agents limits`) before it starts a builder. */
export function BuildersLimitCard() {
  const { t } = useT();
  const { isOwner } = useSession();
  const { feature, save } = useGlobalInt("agent_limit_builders", (value) => t(typeof value === "number" ? "builders.saved" : "builders.cleared", { n: String(value) }));
  const error = useSaveError(save.error);
  if (feature.data === null) return null;
  return (
    <Card as="section" aria-labelledby="builders-limit-title" data-testid="builders-limit-card" className="feature-switches">
      <Card.Header title={t("builders.title")} titleId="builders-limit-title" />
      <Card.Body>
        <p className="subtle">{t("builders.explanation")}</p>
        <LoadError query={feature} what={t("builders.loadError")} />
        {!isOwner ? <p className="subtle" data-testid="builders-limit-owner-only">{t("agents.features.ownerOnlyNote")}</p> : null}
        {feature.data ? (
          <LimitEditor
            label={t("builders.label")}
            feature={feature.data}
            live={null}
            suggestion={null}
            threads={null}
            readOnly={!isOwner}
            pending={save.isPending}
            error={error}
            hint={t("builders.hint")}
            note={t("builders.note")}
            onSave={(value) => { save.reset(); save.mutate({ value, revision: feature.data?.revision ?? 0 }); }}
            testId="builders-limit"
          />
        ) : null}
      </Card.Body>
    </Card>
  );
}

/** CL-232: the chat limit, per author and thread and hour. Always a number (the server refuses an empty one). */
export function DmLimitCard() {
  const { t } = useT();
  const { isOwner } = useSession();
  const { feature, save } = useGlobalInt("dm_per_hour", (value) => t("dmLimit.saved", { n: String(value) }));
  const error = useSaveError(save.error);
  if (feature.data === null) return null;
  return (
    <Card as="section" aria-labelledby="dm-limit-title" data-testid="dm-limit-card" className="feature-switches">
      <Card.Header title={t("dmLimit.title")} titleId="dm-limit-title" />
      <Card.Body>
        <p className="subtle">{t("dmLimit.explanation")}</p>
        <LoadError query={feature} what={t("dmLimit.loadError")} />
        {!isOwner ? <p className="subtle" data-testid="dm-limit-owner-only">{t("agents.features.ownerOnlyNote")}</p> : null}
        {feature.data ? (
          <LimitEditor
            label={t("dmLimit.label")}
            feature={feature.data}
            live={null}
            suggestion={null}
            threads={null}
            readOnly={!isOwner}
            pending={save.isPending}
            error={error}
            minimum={10}
            required
            hint={t("dmLimit.hint")}
            placeholder="120"
            note={null}
            onSave={(value) => { save.reset(); save.mutate({ value, revision: feature.data?.revision ?? 0 }); }}
            testId="dm-limit"
          />
        ) : null}
      </Card.Body>
    </Card>
  );
}

interface SlotsEditorProps { featureKey: GlobalFeatureKey; label: string; testId: string; savedKey: string; clearedKey: string }

function SlotsEditor({ featureKey: key, label, testId, savedKey, clearedKey }: SlotsEditorProps) {
  const { t } = useT();
  const { isOwner } = useSession();
  const { feature, save } = useGlobalInt(key, (value) => t(typeof value === "number" ? savedKey : clearedKey, { n: String(value) }));
  const error = useSaveError(save.error);
  if (feature.data === null) return null;
  return feature.data ? (
    <LimitEditor
      label={label}
      feature={feature.data}
      live={null}
      suggestion={null}
      threads={null}
      readOnly={!isOwner}
      pending={save.isPending}
      error={error}
      minimum={1}
      hint={t("gateSlots.hint")}
      placeholder={t("gateSlots.notManaged")}
      note={null}
      onSave={(value) => { save.reset(); save.mutate({ value, revision: feature.data?.revision ?? 0 }); }}
      testId={testId}
    />
  ) : <LoadError query={feature} what={t("gateSlots.loadError", { label })} />;
}

/** The slot counts of the machine's two semaphores (`ekinsol-gate-slot`). The server stores them; the host pulls and applies them as the
    guard's target, so the load guard stays in charge of the count in force. */
export function GateSlotsCard() {
  const { t } = useT();
  const { isOwner } = useSession();
  return (
    <Card as="section" aria-labelledby="gate-slots-title" data-testid="gate-slots-card" className="feature-switches">
      <Card.Header title={t("gateSlots.title")} titleId="gate-slots-title" />
      <Card.Body>
        <p className="subtle">{t("gateSlots.explanation")}</p>
        {!isOwner ? <p className="subtle" data-testid="gate-slots-owner-only">{t("agents.features.ownerOnlyNote")}</p> : null}
        <SlotsEditor featureKey="gate_slots" label={t("gateSlots.gateLabel")} testId="gate-slots" savedKey="gateSlots.saved" clearedKey="gateSlots.cleared" />
        <SlotsEditor featureKey="light_slots" label={t("gateSlots.lightLabel")} testId="light-slots" savedKey="gateSlots.lightSaved" clearedKey="gateSlots.lightCleared" />
      </Card.Body>
    </Card>
  );
}

/** Settings → Agents: the limits, top to bottom. */
export function AgentsLimits() {
  return (
    <div data-testid="agents-limits">
      <AgentLimitCard />
      <BuildersLimitCard />
      <DmLimitCard />
      <GateSlotsCard />
    </div>
  );
}
