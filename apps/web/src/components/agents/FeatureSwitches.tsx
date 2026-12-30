/* The owner's switches for the installation's flags (T75): Settings → Features (CL-73) holds the general ones
   (`bubbles`). The transition switches (`agents_admin`, `auto_activate_model_rules`, `cross_kind_switch`) are gone (CL-70).
   Made of primitives only: a Card, a Field (checkbox variant, exposed as a switch) per flag and the `card-dialog` for
   the confirmation. Who the owner is comes with the session (`isOwner` of GET /api/auth/me, the check the server's
   owner-only writes make); anyone else sees the switches disabled. A write is a compare-and-swap on the flag's revision. */
import { useState } from "react";
import { useMutation, useQueries, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "../../api/client";
import { globalFeatureKey as featureKey, globalFeatureQuery as featureQuery, putGlobalFeature, storedFeature, useGlobalFeature, useLaneWakesHealth } from "../../api/features";
import { isLiveLead, type GlobalFeatureKey, type PutGlobalFeatureRequest } from "../../api/types";
import { useT } from "../../i18n";
import { usePhoneFlow } from "../../mobile/flow";
import { useAgents } from "../../api/agents";
import { useAssistant, usePutAssistant } from "../../api/assistant";
import { useSession } from "../../state/session";
import { dmKeys } from "../../api/dm";
import { Button, Card, Field } from "../primitives";
import { useToast } from "../Toast";
import { AgentDialog } from "./ActionDialog";
import { BoundaryOnDialog } from "./BoundaryOnDialog";
import "./agents.css";

const KEYS = ["bubbles"] as const satisfies readonly GlobalFeatureKey[];
type Key = (typeof KEYS)[number];
// Literal keys (no template): the i18n test reads them from the source.
const TEXT: Record<Key, { label: string; explanation: string; confirmOn: string; confirmOff: string }> = {
  bubbles: { label: "agents.features.bubbles.label", explanation: "agents.features.bubbles.explanation", confirmOn: "agents.features.bubbles.confirmOn", confirmOff: "agents.features.bubbles.confirmOff" },
};
/** The card: its own title and test id; the general page says so when an older installation has none of the flags. */
const CARD = { keys: KEYS, title: "settings.features.title", titleId: "settings-features-title", testId: "settings-features-card", none: "settings.features.none" } as const;

function Switch({ name, canChange }: { name: Key; canChange: boolean }) {
  const { t } = useT();
  const { toast } = useToast();
  const qc = useQueryClient();
  const feature = useGlobalFeature(name);
  // What the owner was asked to confirm: the value and the revision seen when the dialog opened. A refetch behind the
  // open dialog never changes the question; a revision that went stale meanwhile gets the server's 409.
  const [asking, setAsking] = useState<PutGlobalFeatureRequest | null>(null);
  // What the flag decides is read again: the bubbles.
  const refresh = () => Promise.all([dmKeys.pins, dmKeys.threads].map((queryKey) => qc.invalidateQueries({ queryKey })));
  const set = useMutation({
    mutationFn: (body: PutGlobalFeatureRequest) => putGlobalFeature(name, body),
    onSuccess: ({ feature: saved }) => {
      qc.setQueryData(featureKey(name), saved);
      void refresh();
      toast(t(saved.value ? "agents.features.switchedOn" : "agents.features.switchedOff", { name: t(TEXT[name].label) }));
    },
    // Someone else switched it, or the caller is not the owner after all: show what the server holds now.
    onError: () => { void qc.invalidateQueries({ queryKey: featureKey(name) }); void refresh(); },
  });
  const current = feature.data;
  if (current === null) return null;
  const label = t(TEXT[name].label);
  const on = current?.value === true;
  const code = set.error instanceof ApiError ? set.error.code : null;
  const error = !set.error ? undefined : t(code === "version_conflict" ? "agents.features.conflict" : code === "owner_only" ? "agents.features.ownerOnly" : "agents.features.failed");
  return (
    <div className="feature-switch" data-feature={name} data-state={current ? (on ? "on" : "off") : "loading"}>
      <Field
        control="checkbox"
        role="switch"
        label={<span className="feature-switch-label">{label}</span>}
        checked={on}
        disabled={!canChange || !current || set.isPending}
        onChange={() => { if (!current) return; set.reset(); setAsking({ value: !on, revision: current.revision ?? 0 }); }}
        hint={feature.isError ? t("common.error") : t(TEXT[name].explanation)}
        error={error ?? undefined}
      />
      {asking ? (
        <AgentDialog title={t(asking.value ? "agents.features.confirmOnTitle" : "agents.features.confirmOffTitle", { name: label })} onClose={() => setAsking(null)}>
          <p>{t(asking.value ? TEXT[name].confirmOn : TEXT[name].confirmOff)}</p>
          <div className="notice-actions">
            <Button variant={asking.value ? "primary" : "danger"} onClick={() => { setAsking(null); set.mutate(asking); }}>
              {t(asking.value ? "agents.features.switchOn" : "agents.features.switchOff")}
            </Button>
            <Button onClick={() => setAsking(null)}>{t("common.cancel")}</Button>
          </div>
        </AgentDialog>
      ) : null}
    </div>
  );
}

/** CL-455: lane wakes as ONE switch, "Keep your leads going". On = the server's `nudge` (a short line to the lead when a helper finishes, asks or gets stuck), Off = `off`. The
    third mode, `observe` (record only), has no effect a person can see: the server keeps it, this screen does not offer it, and a stored `observe` reads as Off here. Only the owner
    changes it; a click writes at once (it is a plain, reversible switch), against the revision that was seen. */
function LeadsGoing({ canChange }: { canChange: boolean }) {
  const { t } = useT();
  const phone = usePhoneFlow(); // CL-474: it sends wake messages to the leads on the computers: a phone shows the state only (mobile/flow.tsx)
  const { toast } = useToast();
  const qc = useQueryClient();
  const feature = useGlobalFeature("lane_wakes");
  const set = useMutation({
    mutationFn: (body: PutGlobalFeatureRequest) => putGlobalFeature("lane_wakes", body),
    onSuccess: ({ feature: saved }) => {
      qc.setQueryData(featureKey("lane_wakes"), saved);
      toast(t(saved.value === "nudge" ? "agents.features.leadsGoing.switchedOn" : "agents.features.leadsGoing.switchedOff"));
    },
    onError: () => { void qc.invalidateQueries({ queryKey: featureKey("lane_wakes") }); },
  });
  const current = feature.data;
  const on = current?.value === "nudge";
  // What the server holds NOW (GET /api/health `laneWakes`, given to the owner only): an empty list means every lead (CL-467), so the card says nothing is sent only while the installation has no lead at all.
  const setup = useLaneWakesHealth(on);
  if (current === null) return null; // an older installation has no such flag
  const nothingSent = on && setup.data?.setup != null && setup.data.setup.hasLeads === false;
  const pausedByOperator = on && setup.data?.forcedOff === true; // the operator's brake (CL-467): the owner's switch is kept
  const code = set.error instanceof ApiError ? set.error.code : null;
  const error = !set.error ? undefined : t(code === "version_conflict" ? "agents.features.conflict" : code === "owner_only" ? "agents.features.ownerOnly" : "agents.features.failed");
  return (
    <div className="feature-switch" data-feature="lane_wakes" data-state={current ? (on ? "on" : "off") : "loading"}>
      {phone ? (
        <>
          <p className="feature-switch-label" data-testid="leads-going-state">{t("agents.features.leadsGoing.label")}: {t(on ? "agents.features.leadsGoing.stateOn" : "agents.features.leadsGoing.stateOff")}</p>
          <p className="hint">{t("agents.features.leadsGoing.explanation")}</p>
          <p className="hint" data-testid="leads-going-on-computer">{t("agents.features.leadsGoing.onComputer")}</p>
        </>
      ) : <Field
        control="checkbox"
        role="switch"
        label={<span className="feature-switch-label">{t("agents.features.leadsGoing.label")}</span>}
        checked={on}
        disabled={!canChange || !current || set.isPending}
        onChange={() => { if (!current) return; set.reset(); set.mutate({ value: on ? "off" : "nudge", revision: current.revision ?? 0 }); }}
        hint={feature.isError ? t("common.error") : t("agents.features.leadsGoing.explanation")}
        error={error ?? undefined}
      />}
      {pausedByOperator ? <p className="hint" role="status" data-testid="leads-going-paused">{t("agents.features.leadsGoing.pausedByOperator")}</p> : null}
      {nothingSent ? <p className="hint" role="status" data-testid="leads-going-nothing-sent">{t("agents.features.leadsGoing.nothingSent")}</p> : null}
    </div>
  );
}

/* CL-315 slice 2: how an agent key's writes are held to project membership. Off judges nothing; Log records what On would refuse and refuses nothing (the default); On refuses it
   and tells why only to an agent that can read the thing. Only the owner changes it, and a confirm says what it does; On first shows which agents it would refuse, and
   while it is on the owner sees there what it refused. */
type BoundaryMode = "off" | "log" | "on";
const BOUNDARY_MODES: readonly BoundaryMode[] = ["off", "log", "on"];
// Literal keys (the i18n test reads them from the source).
const BOUNDARY_LABEL: Record<BoundaryMode, string> = { off: "agents.features.boundary.off", log: "agents.features.boundary.log", on: "agents.features.boundary.on" };
// On asks its own dialog, with the list of agents (`BoundaryOnDialog`).
const BOUNDARY_TITLE: Record<Exclude<BoundaryMode, "on">, string> = { off: "agents.features.boundary.confirmOffTitle", log: "agents.features.boundary.confirmLogTitle" };
// The setting does not decide now: the project roles are on, or nobody can read whether they are.
const BOUNDARY_HELD = { roles: "agents.features.boundary.held.roles", unreadable: "agents.features.boundary.held.unreadable" } as const;
const BOUNDARY_TEXT: Record<Exclude<BoundaryMode, "on">, string> = { off: "agents.features.boundary.confirmOff", log: "agents.features.boundary.confirmLog" };

function WriteBoundary({ canChange }: { canChange: boolean }) {
  const { t } = useT();
  const { toast } = useToast();
  const qc = useQueryClient();
  const feature = useGlobalFeature("agent_write_boundary");
  const [asking, setAsking] = useState<{ mode: BoundaryMode; revision: number } | null>(null);
  const [looking, setLooking] = useState(false);
  const set = useMutation({
    mutationFn: (body: PutGlobalFeatureRequest) => putGlobalFeature("agent_write_boundary", body),
    onSuccess: (answer) => {
      const saved = storedFeature(answer);
      qc.setQueryData(featureKey("agent_write_boundary"), saved);
      const mode = String(saved.value);
      toast(t(saved.held ? "agents.features.boundary.setHeld" : "agents.features.boundary.set", { mode: t(BOUNDARY_LABEL[mode === "off" || mode === "on" ? mode : "log"]) }));
    },
    onError: () => { void qc.invalidateQueries({ queryKey: featureKey("agent_write_boundary") }); },
  });
  const current = feature.data;
  if (current === null) return null; // an older installation has no such flag
  const value = String(current?.value ?? "log");
  const held = current?.held ?? null;
  const code = set.error instanceof ApiError ? set.error.code : null;
  const error = !set.error ? undefined : t(code === "version_conflict" ? "agents.features.conflict" : code === "owner_only" ? "agents.features.ownerOnly" : "agents.features.failed");
  return (
    <div className="feature-switch" data-feature="agent_write_boundary" data-state={current ? value : "loading"}>
      <Field
        control="select"
        label={<span className="feature-switch-label">{t("agents.features.boundary.label")}</span>}
        value={value}
        disabled={!canChange || !current || set.isPending}
        onChange={(e) => { if (!current) return; set.reset(); setAsking({ mode: e.target.value as BoundaryMode, revision: current.revision ?? 0 }); }}
        hint={feature.isError ? t("common.error") : t("agents.features.boundary.explanation")}
        error={error ?? undefined}
      >
        {BOUNDARY_MODES.map((mode) => <option key={mode} value={mode}>{t(BOUNDARY_LABEL[mode])}</option>)}
      </Field>
      {held ? <p role="status">{t(BOUNDARY_HELD[held])}</p> : null}
      {(value === "on" || held === "roles") && canChange ? <Button onClick={() => setLooking(true)}>{t("boundaryList.refused.show")}</Button> : null}
      {looking ? <BoundaryOnDialog busy={false} held={held} onClose={() => setLooking(false)} /> : null}
      {asking?.mode === "on" ? (
        <BoundaryOnDialog
          busy={set.isPending}
          held={held}
          turnOn={(list, onError) => set.mutate({ value: "on", revision: asking.revision, list }, { onSuccess: () => setAsking(null), onError })}
          onClose={() => { setAsking(null); set.reset(); }}
        />
      ) : asking ? (
        <AgentDialog title={t(BOUNDARY_TITLE[asking.mode])} onClose={() => setAsking(null)}>
          <p>{held ? t("agents.features.boundary.confirmHeld", { why: t(BOUNDARY_HELD[held]) }) : t(BOUNDARY_TEXT[asking.mode])}</p>
          <div className="notice-actions">
            <Button variant="primary" onClick={() => { setAsking(null); set.mutate({ value: asking.mode, revision: asking.revision }); }}>
              {t("agents.features.boundary.confirm")}
            </Button>
            <Button onClick={() => setAsking(null)}>{t("common.cancel")}</Button>
          </div>
        </AgentDialog>
      ) : null}
    </div>
  );
}

/** CL-468: who the automation builder's chat talks to. "Default" = the lead of the Inbox project; the owner may name any enabled lead agent. A choice that points at an agent that is gone or off is not replaced by the default: the chat says there is no assistant. */
function AssistantChoice({ canChange }: { canChange: boolean }) {
  const { t } = useT();
  const assistant = useAssistant();
  const agents = useAgents();
  const put = usePutAssistant();
  if (!assistant.data) return null;
  const leads = (agents.data?.agents ?? []).filter((a) => isLiveLead(a));
  const stored = assistant.data.stored ? (assistant.data.assistant?.id ?? "__gone") : "";
  const code = put.error instanceof ApiError ? put.error.code : null;
  const error = !put.error ? undefined : t(code === "owner_only" ? "agents.features.ownerOnly" : "agents.features.failed");
  return (
    <div className="feature-switch" data-feature="assistant" data-state={stored === "" ? "default" : "set"}>
      <Field
        control="select"
        label={<span className="feature-switch-label">{t("agents.features.assistant.label")}</span>}
        value={stored}
        disabled={!canChange || put.isPending}
        onChange={(e) => put.mutate(e.target.value === "" ? null : e.target.value)}
        hint={assistant.data.assistant ? t("agents.features.assistant.now", { name: assistant.data.assistant.displayName }) : t("agents.features.assistant.none")}
        error={error ?? undefined}
      >
        <option value="">{t("agents.features.assistant.default")}</option>
        {stored === "__gone" ? <option value="__gone" disabled>{t("agents.features.assistant.gone")}</option> : null}
        {leads.map((a) => <option key={a.id} value={a.id}>{a.displayName}</option>)}
      </Field>
    </div>
  );
}

export function FeatureSwitches() {
  const { t } = useT();
  const { keys, title, titleId, testId, none } = CARD;
  // The owner comes with the session (`isOwner` of GET /api/auth/me: the check the server's owner-only writes make).
  // Fail closed: anything but a plain true leaves the switches disabled.
  const { isOwner, isAdmin } = useSession();
  const flags = useQueries({ queries: keys.map(featureQuery) });
  const lane = useGlobalFeature("lane_wakes");
  const boundary = useGlobalFeature("agent_write_boundary");
  // an installation without any of these flags (the lane wakes row is one of them, for admins)
  const missing = flags.every((flag) => flag.data === null) && (!isAdmin || (lane.data === null && boundary.data === null));
  return (
    <Card as="section" aria-labelledby={titleId} data-testid={testId} className="feature-switches">
      <Card.Header title={t(title)} titleId={titleId} />
      <Card.Body>
        {missing ? <p className="subtle" data-testid={`${testId}-none`}>{t(none)}</p> : null}
        {!missing && !isOwner ? <p className="subtle" data-testid={`${testId}-owner-only`}>{t("agents.features.ownerOnlyNote")}</p> : null}
        {flags.every((flag) => flag.data === null) ? null : keys.map((key) => <Switch key={key} name={key} canChange={isOwner} />)}
        {isAdmin ? <LeadsGoing canChange={isOwner} /> : null}
        {isAdmin ? <WriteBoundary canChange={isOwner} /> : null}
        {isAdmin ? <AssistantChoice canChange={isOwner} /> : null}
      </Card.Body>
    </Card>
  );
}
