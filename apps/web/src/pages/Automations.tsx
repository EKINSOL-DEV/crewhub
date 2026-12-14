/* /p/:slug/automations (CL-312 S1b): the project's automations by the moment of a ticket's life they act at, the project's On/Off switch and each automation's own. Owners and admins
   switch and delete; members read. S1 stores and shows: nothing is carried out, so there is no builder here yet (a disabled "New automation"), no runs and no proposals. A 409
   `version_conflict` reloads the list and says so. */
import { lazy, Suspense, useMemo, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import type { AutomationMoment, AutomationOut } from "../api/types";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { ArchivedBanner, ProjectLookupError, useProjectState } from "../components/board/ArchivedProject";
import { Button, Card, Chip, Field, Menu } from "../components/primitives";
import { useFillHeight } from "../components/automations/graph/useFillHeight";
import { RuleTemplate } from "../components/automations/RuleTemplate";
import { inMoment, MOMENT_FALLBACK, sentenceOf } from "../components/automations/sentence";
import { replaceBody, useAgentNames, useAutomationSchema, useAutomations, useDeclineProposal, useDeleteAutomation, useOpenProposal, usePutAutomation, usePutAutomationSettings } from "../api/automations";
import { DeleteConfirm, ProposalButtons } from "../components/automations/RuleButtons";
import { useConflictFail, useRuleList } from "../components/automations/useRuleList";
import { ConflictNotice } from "../components/automations/ConflictNotice";
import { ProjectNotFound } from "../components/ProjectNotFound";
import { LoadError } from "../components/LoadError";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import AutomationsPhone from "../mobile/pages/Automations";
import { useSession } from "../state/session";
import "../components/board/board.css";
import "../components/automations/automations.css";

/* CL-496 S2: the graph is its own chunk (the node library and its CSS); it loads only when the Graph view of this desktop page is open, never on a phone. */
const AutomationsGraph = lazy(() => import("../components/automations/graph/AutomationsGraph"));

function AutomationCard({ a, slug, canWrite, onConflict }: { a: AutomationOut; slug: string; canWrite: boolean; onConflict: () => void }) {
  const { t } = useT();
  const put = usePutAutomation(slug);
  const del = useDeleteAutomation(slug);
  const [asking, setAsking] = useState(false);
  const on = a.state === "on";
  const fail = useConflictFail(onConflict);
  const toggle = (next: boolean) => put.mutate({ id: a.id, body: replaceBody(a, next ? "on" : "off") }, { onError: fail });
  const state = t(`automations.state.${a.state === "on" || a.state === "off" ? a.state : "draft"}`);
  return (
    <Card as="article" aria-label={a.name} data-testid="automation" data-automation={a.id} data-state={a.state}>
      <Card.Body>
        <div className="automation-card">
          <div>
            <p className="automation-name">{a.name}</p>
            <p className="automation-sentence">{sentenceOf(t, a)}</p>
            {canWrite ? null : <p className="automation-meta muted text-sm"><Chip>{state}</Chip></p>}
          </div>
          {canWrite ? (
            <div className="automation-controls">
              <Field control="checkbox" label={state} aria-label={t("automations.toggle", { name: a.name, state })} checked={on} disabled={put.isPending || a.state === "draft"} onChange={(e) => toggle(e.target.checked)} data-testid="automation-toggle" />
              <Button size="sm" variant="ghost" to={`/p/${slug}/automations/${a.id}/edit`} data-testid="automation-edit">{t("automations.edit")}</Button>
              <Menu
                trigger="more"
                name={t("automations.more", { name: a.name })}
                items={[{ label: t("automations.delete"), danger: true, onSelect: () => setAsking(true) }]}
              />
            </div>
          ) : (
            <div className="automation-controls"><Button size="sm" variant="ghost" to={`/p/${slug}/automations/${a.id}/edit`} data-testid="automation-view">{t("automations.view")}</Button></div>
          )}
          {asking && canWrite ? (
            <DeleteConfirm className="automation-confirm" ask={t("automations.delete.ask", { name: a.name })} testId="automation-delete-confirm" del={del} target={{ id: a.id, version: a.version }} fail={fail}
              words={{ confirm: t("automations.delete.confirm"), cancel: t("automations.delete.cancel"), deleted: t("automations.deleted") }} onClose={() => setAsking(false)} />
          ) : null}
        </div>
      </Card.Body>
    </Card>
  );
}

/* A lead's proposal (CL-312 S5): who proposed it, why, and the rule as a sentence. Only a person opens it (into a draft, then the builder) or declines it; members read. */
function ProposalCard({ p, slug, canWrite, byName, changes, onConflict }: { p: AutomationOut; slug: string; canWrite: boolean; byName: string; changes: AutomationOut | undefined; onConflict: () => void }) {
  const { t } = useT();
  const navigate = useNavigate();
  const open = useOpenProposal(slug);
  const decline = useDeclineProposal(slug);
  const fail = useConflictFail(onConflict);
  return (
    <Card as="article" aria-label={p.name} data-testid="proposal" data-automation={p.id}>
      <Card.Body>
        <div className="automation-card">
          <div>
            <p className="proposal-by"><Chip>{t("automations.proposal.by", { name: byName })}</Chip></p>
            <p className="automation-name">{p.name}</p>
            {p.reason ? <p className="proposal-reason" data-testid="proposal-reason">{t("automations.proposal.reason", { reason: p.reason })}</p> : null}
            <p className="automation-sentence">{sentenceOf(t, p)}</p>
            {p.changeOf ? (
              <p className="proposal-change muted text-sm" data-testid="proposal-change">
                {changes ? t("automations.proposal.change", { name: changes.name }) : t("automations.proposal.change.gone")}. {t("automations.proposal.change.hint")}
              </p>
            ) : null}
          </div>
          {canWrite ? (
            <div className="automation-controls">
              <ProposalButtons target={p} testIds={{ open: "proposal-open", decline: "proposal-decline" }} open={open} decline={decline} fail={fail} opened={(r) => navigate(`/p/${slug}/automations/${r.automation.id}/edit`)}
                words={{ open: t("automations.proposal.open"), decline: t("automations.proposal.decline"), declined: t("automations.proposal.declined") }} />
            </div>
          ) : null}
        </div>
      </Card.Body>
    </Card>
  );
}

/* CL-474: under 40rem the phone view (src/mobile) shows the automations as rows; the desktop page below is unchanged. */
export default function AutomationsPage() {
  return usePageLayout() ? <AutomationsPhone /> : <DesktopAutomations />;
}

function DesktopAutomations() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const { isAdmin } = useSession();
  const project = useProjectState(slug);
  const schema = useAutomationSchema();
  const list = useAutomations(slug);
  const putSettings = usePutAutomationSettings(slug);
  /* The graph is the default on a desktop (CL-496, the owner); `?view=list` opens the list, and the address keeps it. No stored choice: the address is the only memory. */
  const [params, setParams] = useSearchParams();
  const graphView = params.get("view") !== "list";
  const setView = (v: "list" | "graph") => setParams((p) => { const n = new URLSearchParams(p); if (v === "list") n.set("view", "list"); else n.delete("view"); return n; }, { replace: true });
  const missing = project.state === "missing";
  const fill = useRef<HTMLDivElement>(null);
  useFillHeight(fill, graphView && list.data !== undefined); // the graph takes the height of the window (CL-518)
  /* An archived project's automations are shown and read-only (the server refuses a write there), as for a member. */
  const writable = isAdmin && project.state === "active";
  const moments: AutomationMoment[] = schema.data?.schema.moments ?? MOMENT_FALLBACK;
  const automations = useMemo(() => list.data?.automations ?? [], [list.data]);
  const proposals = useMemo(() => list.data?.proposals ?? [], [list.data]);
  const nameOf = useAgentNames(isAdmin);
  const settings = list.data?.settings;
  const { conflict, setConflict, setEnabled } = useRuleList({ putSettings, settings });
  const enabled = settings?.enabled === true;

  return (
    <main data-testid="page-automations">
      <div className="page">
        {missing ? (
          <ProjectNotFound text={t("automations.notFound")} />
        ) : project.state === "error" ? (
          <ProjectLookupError onRetry={project.retry} />
        ) : (
          <>
            <ProjectTabs slug={slug} search="" current="automations" archived={project.archived} />
            {project.archived ? <ArchivedBanner project={project.archived} /> : null}
            <section className="automations-page" data-view={graphView ? "graph" : "list"} aria-label={t("automations.page")}>
              <LoadError query={list} what={t("automations.loadError")} />
              {list.isPending ? <p role="status">{t("common.loading")}</p> : null}
              {conflict ? <ConflictNotice testId="automations-conflict" onDismiss={() => setConflict(false)} /> : null}
              {settings ? (
                <div className="automations-head">
                  <div className="automations-switch">
                    {writable ? (
                      <Field control="checkbox" label={t("automations.switch", { state: enabled ? t("automations.switch.on") : t("automations.switch.off") })} checked={enabled} disabled={putSettings.isPending}
                        onChange={(e) => setEnabled(e.target.checked)} data-testid="automations-switch" />
                    ) : (
                      <p data-testid="automations-switch-readonly">{t("automations.switch", { state: enabled ? t("automations.switch.on") : t("automations.switch.off") })}</p>
                    )}
                    <p className="automations-switch-hint muted text-sm">{t("automations.switch.hint")}</p>
                    <p className="automations-switch-hint muted text-sm">{t("automations.runsWhen")}</p>
                    {writable || project.archived ? null : <p className="automations-switch-hint muted text-sm">{t("automations.readOnly")}</p>}
                  </div>
                  <div className="automations-actions">
                    <div className="automations-views" role="group" aria-label={t("automations.view.label")}>
                      <Button size="sm" variant={graphView ? "default" : "primary"} aria-pressed={!graphView} onClick={() => setView("list")} data-testid="automations-view-list">{t("automations.view.list")}</Button>
                      <Button size="sm" variant={graphView ? "primary" : "default"} aria-pressed={graphView} onClick={() => setView("graph")} data-testid="automations-view-graph">{t("automations.view.graph")}</Button>
                    </div>
                    {/* in the graph view the toolbar holds the one "New automation" */}
                    {writable && !graphView ? <Button variant="primary" to={`/p/${slug}/automations/new`} data-testid="automations-new">{t("automations.new")}</Button> : null}
                  </div>
                </div>
              ) : null}
              {settings ? <RuleTemplate slug={slug} writable={writable} /> : null}
              {proposals.length > 0 && !graphView ? (
                <section className="automation-proposals" aria-label={t("automations.proposals.title")} data-testid="proposals">
                  <div>
                    <p className="automation-proposals-title">{t("automations.proposals.title")}</p>
                    <p className="automations-switch-hint muted text-sm">{t("automations.proposals.hint")}</p>
                  </div>
                  {proposals.map((p) => (
                    <ProposalCard key={p.id} p={p} slug={slug} canWrite={writable} byName={p.proposedBy ? nameOf(p.proposedBy) : ""} changes={automations.find((a) => a.id === p.changeOf)} onConflict={() => setConflict(true)} />
                  ))}
                </section>
              ) : null}
              {list.data && graphView ? (
                <div className="graph-fill" ref={fill}>
                <Suspense fallback={<p role="status">{t("automations.graph.loading")}</p>}>
                  <AutomationsGraph slug={slug} automations={[...automations, ...proposals]} enabled={enabled} writable={writable}
                    renderProposal={(p, close) => <ProposalCard p={p} slug={slug} canWrite={writable} byName={p.proposedBy ? nameOf(p.proposedBy) : ""} changes={automations.find((a) => a.id === p.changeOf)} onConflict={() => { close(); setConflict(true); }} />} />
                </Suspense>
                </div>
              ) : null}
              {list.data && !graphView && automations.length === 0 ? (
                <Card as="section" aria-label={t("automations.empty.title")}>
                  <Card.Body><div className="empty"><h2 className="empty-title">{t("automations.empty.title")}</h2><p className="empty-text">{t("automations.empty.text")}</p></div></Card.Body>
                </Card>
              ) : null}
              {list.data && !graphView && automations.length > 0 ? (
                <div className="automations-life" aria-label={t("automations.life")}>
                  {moments.map((m) => {
                    const here = inMoment(automations, m);
                    return (
                      <section key={m} className="automation-moment" data-moment={m} aria-label={t(`automations.moment.${m}`)}>
                        <div>
                          <p className="automation-moment-name">{t(`automations.moment.${m}`)}</p>
                          <p className="automation-moment-sub muted text-sm">{t(`automations.moment.count.${here.length === 0 ? "zero" : here.length === 1 ? "one" : "other"}`, { n: here.length })}</p>
                        </div>
                        <div className="automation-list">
                          {here.length === 0 ? <p className="automation-meta muted text-sm">{t("automations.moment.none")}</p> : null}
                          {here.map((a) => <AutomationCard key={a.id} a={a} slug={slug} canWrite={writable} onConflict={() => setConflict(true)} />)}
                        </div>
                      </section>
                    );
                  })}
                </div>
              ) : null}
            </section>
          </>
        )}
      </div>
    </main>
  );
}
