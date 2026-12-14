/* A project's Automations on a phone (CL-474 slice 9c): the automations of each moment of a ticket's life as the kit's rows (name, the rule as one sentence) with the
   on/off switch on the right, a more button that opens the row's actions in a sheet (Edit, Delete and its confirmation), a + in the app bar for New automation, the
   project's own switch on top, and a lead's proposals as rows that open in a sheet. The same hooks, actions and permissions as the desktop page (owners and admins
   switch, delete and propose-handle; members read), the same 409 handling. */
import { useCallback, useMemo } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import type { AutomationMoment, AutomationOut } from "../../api/types";
import { LoadError } from "../../components/LoadError";
import { ArchivedBanner, ProjectLookupError, useProjectState } from "../../components/board/ArchivedProject";
import { Icon } from "../../components/Icon";
import { Button, Chip, Field } from "../../components/primitives";
import { RuleTemplate } from "../../components/automations/RuleTemplate";
import { inMoment, MOMENT_FALLBACK, sentenceOf } from "../../components/automations/sentence";
import { replaceBody, useAgentNames, useAutomationSchema, useAutomations, useDeclineProposal, useDeleteAutomation, useOpenProposal, usePutAutomation, usePutAutomationSettings } from "../../api/automations";
import { useConflictFail, useRuleList } from "../../components/automations/useRuleList";
import { ConflictNotice } from "../../components/automations/ConflictNotice";
import { ProjectNotFound } from "../../components/ProjectNotFound";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { ProposalSheet, RowSheet, useRowSheets } from "../RowSheets";
import { useProjectBar } from "../projectBar";
import "../phone.css";
import "../../components/board/board.css";
import "../../components/automations/automations.css";
import "./projectphone.css";
import "./automations-phone.css";
import { NO_ACTION } from "../appbar";

function AutomationRow({ a, slug, canWrite, onConflict, onMore }: { a: AutomationOut; slug: string; canWrite: boolean; onConflict: () => void; onMore: (id: string, opener: HTMLElement) => void }) {
  const { t } = useT();
  const fail = useConflictFail(onConflict);
  const put = usePutAutomation(slug);
  const on = a.state === "on";
  const state = t(`automations.state.${a.state === "on" || a.state === "off" ? a.state : "draft"}`);
  const toggle = (next: boolean) => put.mutate({ id: a.id, body: replaceBody(a, next ? "on" : "off") }, { onError: fail });
  return (
    <li className="phone-row" data-testid="automation" data-automation={a.id} data-state={a.state}>
      <Link className="row-stack" to={`/p/${slug}/automations/${a.id}/edit`} aria-label={`${a.name}. ${sentenceOf(t, a)}`}>
        <span className="row-stack-title">{a.name}</span>
        <span className="row-stack-meta">{sentenceOf(t, a)}</span>
      </Link>
      {canWrite ? (
        <>
          <Field control="checkbox" label={state} aria-label={t("automations.toggle", { name: a.name, state })} checked={on} disabled={put.isPending || a.state === "draft"} onChange={(e) => toggle(e.target.checked)} data-testid="automation-toggle" />
          <Button variant="ghost" size="sm" iconOnly icon={<Icon name="more" />} aria-label={t("automations.more", { name: a.name })} aria-haspopup="dialog" onClick={(e) => onMore(a.id, e.currentTarget)} />
        </>
      ) : <Chip>{state}</Chip>}
    </li>
  );
}

export default function AutomationsPhone() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const navigate = useNavigate();
  const { isAdmin } = useSession();
  const project = useProjectState(slug);
  const schema = useAutomationSchema();
  const list = useAutomations(slug);
  const putSettings = usePutAutomationSettings(slug);
  const del = useDeleteAutomation(slug);
  const open = useOpenProposal(slug);
  const decline = useDeclineProposal(slug);
  const missing = project.state === "missing";
  /* An archived project's automations are shown and read-only (the server refuses a write there), as for a member. */
  const writable = isAdmin && project.state === "active";
  const moments: AutomationMoment[] = schema.data?.schema.moments ?? MOMENT_FALLBACK;
  const automations = useMemo(() => list.data?.automations ?? [], [list.data]);
  const proposals = useMemo(() => list.data?.proposals ?? [], [list.data]);
  const nameOf = useAgentNames(isAdmin);
  const settings = list.data?.settings;
  const enabled = settings?.enabled === true;
  const { conflict, setConflict, fail, setEnabled } = useRuleList({ putSettings, settings });
  const onConflict = useCallback(() => setConflict(true), []);
  const { sheet, opener, onMore, openProposal, rowSheet, proposalSheet, closeStale, close, ask } = useRowSheets(automations, proposals);

  /* The + is there for owners and admins once the settings are loaded and the project is found (the desktop's New automation button has the same rule). */
  const usable = writable && !!settings;
  const plus = useMemo(() => <Button variant="primary" size="sm" iconOnly to={`/p/${slug}/automations/new`} icon={<Icon name="plus" />} aria-label={t("automations.new")} data-testid="automations-new" />, [t, slug]);
  useProjectBar({ slug, current: "automations", archived: project.archived, search: "", end: usable ? plus : NO_ACTION });

  if (project.state === "error")
    return (
      <main data-testid="page-automations">
        <ProjectLookupError onRetry={project.retry} />
      </main>
    );
  if (missing)
    return (
      <main data-testid="page-automations">
        <ProjectNotFound text={t("automations.notFound")} />
      </main>
    );
  closeStale(!!list.data);
  return (
    <main data-testid="page-automations">
      <div className="phone-page phone-project phone-automations" aria-label={t("automations.page")}>
        {project.archived ? <ArchivedBanner project={project.archived} /> : null}
        <LoadError query={list} what={t("automations.loadError")} />
        {list.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
        {conflict ? <ConflictNotice testId="automations-conflict" onDismiss={() => setConflict(false)} /> : null}
        {settings ? (
          <div className="phone-switch">
            {writable ? (
              <Field control="checkbox" label={t("automations.switch", { state: enabled ? t("automations.switch.on") : t("automations.switch.off") })} checked={enabled} disabled={putSettings.isPending} onChange={(e) => setEnabled(e.target.checked)} data-testid="automations-switch" />
            ) : (
              <p data-testid="automations-switch-readonly">{t("automations.switch", { state: enabled ? t("automations.switch.on") : t("automations.switch.off") })}</p>
            )}
            <p>{t("automations.switch.hint")}</p>
            <p>{t("automations.runsWhen")}</p>
            {writable || project.archived ? null : <p>{t("automations.readOnly")}</p>}
          </div>
        ) : null}
        {settings ? <div className="phone-template"><RuleTemplate slug={slug} writable={writable} /></div> : null}
        {proposals.length > 0 ? (
          <section aria-label={t("automations.proposals.title")} data-testid="proposals">
            <div className="phone-group-head"><h2>{t("automations.proposals.title")}</h2></div>
            <p className="phone-hint">{t("automations.proposals.hint")}</p>
            <ul className="phone-list">
              {proposals.map((p) => (
                <li key={p.id} className="phone-row" data-testid="proposal" data-automation={p.id}>
                  <div className="row-stack">
                    <span className="row-stack-title">{p.name}</span>
                    <span className="row-stack-meta">{[p.proposedBy ? t("automations.proposal.by", { name: nameOf(p.proposedBy) }) : "", sentenceOf(t, p)].filter(Boolean).join(" · ")}</span>
                  </div>
                  <Button size="sm" aria-haspopup="dialog" aria-label={t("automations.phone.review", { name: p.name })} onClick={(e) => openProposal(e, p.id)}>{t("automations.phone.review.button")}</Button>
                </li>
              ))}
            </ul>
          </section>
        ) : null}
        {list.data && automations.length === 0 ? (
          <div className="empty phone-empty-block">
            <h2 className="empty-title">{t("automations.empty.title")}</h2>
            <p className="empty-text">{t("automations.empty.text")}</p>
          </div>
        ) : null}
        {list.data && automations.length > 0 ? moments.map((m) => {
          const here = inMoment(automations, m);
          return (
            <section key={m} data-moment={m} aria-label={t(`automations.moment.${m}`)}>
              <div className="phone-group-head">
                <h2>{t(`automations.moment.${m}`)}</h2>
                <small>{t(`automations.moment.count.${here.length === 0 ? "zero" : here.length === 1 ? "one" : "other"}`, { n: here.length })}</small>
              </div>
              {here.length === 0 ? <p className="phone-hint">{t("automations.moment.none")}</p> : (
                <ul className="phone-list" aria-label={t("automations.phone.rows")}>
                  {here.map((a) => <AutomationRow key={a.id} a={a} slug={slug} canWrite={writable} onConflict={onConflict} onMore={onMore} />)}
                </ul>
              )}
            </section>
          );
        }) : null}
      </div>
      {rowSheet && writable && sheet?.kind === "row" ? (
        <RowSheet title={rowSheet.name} opener={opener} onClose={close} asking={sheet.asking} ask={t("automations.delete.ask", { name: rowSheet.name })}
          choices={[{ value: "edit", label: t("automations.edit") }, { value: "delete", label: t("automations.delete"), danger: true }]}
          onPick={(v) => (v === "edit" ? void navigate(`/p/${slug}/automations/${rowSheet.id}/edit`) : ask(rowSheet.id))}
          testId="automation-delete-confirm" words={{ confirm: t("automations.delete.confirm"), cancel: t("automations.delete.cancel"), deleted: t("automations.deleted") }}
          del={del} target={{ id: rowSheet.id, version: rowSheet.version }} fail={fail} />
      ) : null}
      {proposalSheet ? (
        <ProposalSheet title={t("automations.phone.proposal", { name: proposalSheet.name })} opener={opener} onClose={close} writable={writable} target={{ id: proposalSheet.id, version: proposalSheet.version }}
          testIds={{ open: "proposal-open", decline: "proposal-decline" }} words={{ open: t("automations.proposal.open"), decline: t("automations.proposal.decline"), declined: t("automations.proposal.declined") }}
          open={open} decline={decline} opened={(r) => navigate(`/p/${slug}/automations/${r.automation.id}/edit`)} fail={fail}>
          <p className="phone-sheet-text">{proposalSheet.proposedBy ? t("automations.proposal.by", { name: nameOf(proposalSheet.proposedBy) }) : ""}</p>
          {proposalSheet.reason ? <p className="phone-sheet-text" data-testid="proposal-reason">{t("automations.proposal.reason", { reason: proposalSheet.reason })}</p> : null}
          <p className="phone-sheet-text">{sentenceOf(t, proposalSheet)}</p>
          {proposalSheet.changeOf ? (
            <p className="phone-sheet-text" data-testid="proposal-change">
              {automations.find((a) => a.id === proposalSheet.changeOf) ? t("automations.proposal.change", { name: automations.find((a) => a.id === proposalSheet.changeOf)?.name ?? "" }) : t("automations.proposal.change.gone")}. {t("automations.proposal.change.hint")}
            </p>
          ) : null}
        </ProposalSheet>
      ) : null}
    </main>
  );
}
