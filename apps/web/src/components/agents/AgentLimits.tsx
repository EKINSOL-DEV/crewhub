/* CL-88: the simultaneous-agent limits in Settings. One editor, two places: the Features card of a project (its row, an admin
   changes it) and the card on Settings → Features (the whole installation, the owner changes it). Made of primitives only: Card,
   Field (a text input that takes digits: a number input lets `e` and `-` through as an empty value), Chip and Button. Empty = no limit. The suggestion comes from the server's thread count ("measured by the
   server") and is only put into the field by "Apply the suggestion"; saving is the person's second click, never automatic.
   A lane that the lane watcher has not observed counts as live, so the live count may include lanes that are not running. */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "../../api/client";
import { capacityKey, globalFeatureKey, globalFeatureQuery, putGlobalFeature, useCapacity } from "../../api/features";
import type { FeatureOut, PutGlobalFeatureRequest } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { LoadError } from "../LoadError";
import { Button, Card, Chip, Field } from "../primitives";
import { useToast } from "../Toast";
import { limitReached, limitText, MAX_LIMIT, parseLimit } from "./limits";
import "./agents.css";

interface EditorProps {
  /** The visible label of the number field. */
  label: string;
  feature: FeatureOut;
  live: number | null;
  /** The suggested value, or null while the server's measure is not known. */
  suggestion: number | null;
  threads: number | null;
  readOnly: boolean;
  pending: boolean;
  error?: string;
  onSave: (value: number | null) => void;
  testId: string;
  /** CL-118: the same editor serves the builder limit and the gate slots; each says what its empty field means. Defaults: the agent limit. */
  minimum?: number;
  hint?: string;
  placeholder?: string;
  /** The note under the editor; null leaves it out (it is about unobserved lanes, which only the agent limit counts). */
  note?: string | null;
  /** CL-232: a limit that always has a number (the chat limit): an empty field is not a value. */
  required?: boolean;
}

export function LimitEditor({ label, feature, live, suggestion, threads, readOnly, pending, error, onSave, testId, minimum = 0, hint, placeholder, note, required = false }: EditorProps) {
  const { t } = useT();
  const saved = limitText(feature.value);
  // The field restarts from the server's copy whenever its revision changes (a save of mine, a refetch after a conflict).
  const [draft, setDraft] = useState({ revision: feature.revision, text: saved });
  const text = draft.revision === feature.revision ? draft.text : saved;
  const parsed = parseLimit(text, feature.maximum ?? MAX_LIMIT, feature.minimum ?? minimum);
  const invalid = parsed === "invalid" || (required && parsed === null);
  const unchanged = text.trim() === saved;
  const set = (next: string) => setDraft({ revision: feature.revision, text: next });
  const limit = typeof feature.value === "number" ? feature.value : null;
  return (
    <div className="limit-editor" data-testid={testId}>
      <div className="limit-editor-row">
        <Field
          label={label}
          type="text"
          inputMode="numeric"
          autoComplete="off"
          value={text}
          placeholder={placeholder ?? t("agentLimit.noLimit")}
          disabled={readOnly || pending}
          error={invalid ? t("agentLimit.invalid", { min: feature.minimum ?? minimum, max: feature.maximum ?? MAX_LIMIT }) : error}
          hint={hint ?? t("agentLimit.hint")}
          onChange={(e) => set(e.target.value)}
          data-testid={`${testId}-input`}
        />
        <div className="limit-editor-actions">
          <Button wrap variant="primary" disabled={readOnly || pending || invalid || unchanged} onClick={() => parsed !== "invalid" && !invalid && onSave(parsed)} data-testid={`${testId}-save`}>
            {t("common.save")}
          </Button>
          {suggestion !== null ? (
            <Button wrap disabled={readOnly || pending || text.trim() === String(suggestion)} onClick={() => set(String(suggestion))} data-testid={`${testId}-apply`}>
              {t("agentLimit.apply", { n: suggestion })}
            </Button>
          ) : null}
        </div>
      </div>
      <div className="limit-editor-facts">
        {live !== null ? (
          <span data-testid={`${testId}-live`} data-reached={limitReached(limit, live) ? "true" : "false"}>
            {limitReached(limit, live) ? (
              <Chip.Attention title={t("agentLimit.reachedTitle")}>{t("agentLimit.live", { n: live })}</Chip.Attention>
            ) : (
              <Chip title={t("agentLimit.liveTitle")}>{t("agentLimit.live", { n: live })}</Chip>
            )}
          </span>
        ) : null}
        {suggestion !== null && threads !== null ? (
          <span className="subtle" data-testid={`${testId}-suggestion`}>{t("agentLimit.suggested", { n: suggestion, threads })}</span>
        ) : null}
      </div>
      {note === null ? null : <p className="subtle" data-testid={`${testId}-unobserved`}>{note ?? t("agentLimit.unobserved")}</p>}
    </div>
  );
}

const globalKey = globalFeatureKey("agent_limit_total");

/** Settings → Features: the limit of the whole installation. The owner changes it; anyone else sees it read only. */
export function AgentLimitCard() {
  const { t } = useT();
  const { toast } = useToast();
  const qc = useQueryClient();
  const { isOwner } = useSession();
  const capacity = useCapacity();
  const feature = useQuery(globalFeatureQuery("agent_limit_total")); // null: an older installation has no such limit
  const save = useMutation({
    mutationFn: (body: PutGlobalFeatureRequest) => putGlobalFeature("agent_limit_total", body),
    onSuccess: ({ feature: saved }) => {
      qc.setQueryData(globalKey, saved);
      void qc.invalidateQueries({ queryKey: capacityKey });
      toast(t(typeof saved.value === "number" ? "agentLimit.savedTotal" : "agentLimit.clearedTotal", { n: String(saved.value) }));
    },
    onError: () => { void qc.invalidateQueries({ queryKey: globalKey }); },
  });
  if (feature.data === null) return null;
  const code = save.error instanceof ApiError ? save.error.code : null;
  const error = !save.error ? undefined : t(code === "version_conflict" ? "agents.features.conflict" : code === "owner_only" ? "agents.features.ownerOnly" : "agents.features.failed");
  return (
    <Card as="section" aria-labelledby="agent-limit-title" data-testid="agent-limit-card" className="feature-switches">
      <Card.Header title={t("agentLimit.title")} titleId="agent-limit-title" />
      <Card.Body>
        <p className="subtle">{t("agentLimit.explanation")}</p>
        <LoadError query={feature} what={t("agentLimit.loadError")} />
        {!isOwner ? <p className="subtle" data-testid="agent-limit-owner-only">{t("agents.features.ownerOnlyNote")}</p> : null}
        {feature.data ? (
          <LimitEditor
            label={t("agentLimit.totalLabel")}
            feature={feature.data}
            live={capacity.data?.total.live ?? null}
            suggestion={capacity.data?.suggestion.total ?? null}
            threads={capacity.data?.threads ?? null}
            readOnly={!isOwner}
            pending={save.isPending}
            error={error}
            onSave={(value) => { save.reset(); save.mutate({ value, revision: feature.data?.revision ?? 0 }); }}
            testId="agent-limit-total"
          />
        ) : null}
      </Card.Body>
    </Card>
  );
}
