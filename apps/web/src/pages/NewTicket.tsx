/* /new?project=<slug>: create a ticket, then go to /t/<key>. Links are detected by the server (POST /api/links/detect)
   only to show their type here; the ticket itself is created with `links: [{text}]`. */
import { useMemo, useRef, useState, type FormEvent } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useProjects } from "../api/projects";
import type { Kind, LinkMatch, Priority, Status } from "../api/types";
import { KINDS, PRIORITIES } from "../api/types";
import { Icon } from "../components/Icon";
import { Button, Card, Chip, Field } from "../components/primitives";
import RichTextEditor, { type RichDoc } from "../components/richtext/RichTextEditor";
import { useToast } from "../components/Toast";
import { editorTemplates, templateKept } from "../components/ticket/templates";
import { useResolvedTemplate, useTicketTemplates } from "../api/ticketTemplates";
import { useMilestoneOptions, useMilestonesEnabled } from "../api/milestones";
import { useProjectTypes } from "../api/projectTypes";
import { detectLinks, useCreateTicket, useLinkTypes } from "../api/tickets";
import { usePrincipals } from "../api/principals";
import { TicketLinkChip } from "../components/ticket/LinkChip";
import { isEmptyDoc } from "../components/ticket/Rich";
import "../components/ticket/ticket.css";
import { AdvancedRules } from "../components/rules/AdvancedRules";
import { useProjectRules } from "../api/rules";
import { changedKeys, draftProblems, valuesOf, wireValue, type Values } from "../components/rules/ruleModel";
import { ApiError } from "../api/client";
import { MissingHint, ticketChecks } from "../components/MissingHint";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { useSession } from "../state/session";
import { NewTicketPhone } from "../mobile/pages/NewTicketPhone";

/* "Create another" (CL-203) is remembered for the session: a person who files several tickets in a row keeps the choice between them. */
const ANOTHER_KEY = "chl.newticket.another";
const readAnother = (): boolean => {
  try {
    return sessionStorage.getItem(ANOTHER_KEY) === "1";
  } catch {
    return false; // storage blocked: the page works without it
  }
};
const writeAnother = (on: boolean) => {
  try {
    sessionStorage.setItem(ANOTHER_KEY, on ? "1" : "0");
  } catch {
    /* not remembered */
  }
};

/* A new ticket starts in Backlog (parked) or Planned (picked up by the lead). */
const STATUSES: readonly Status[] = ["backlog", "planned"];

interface PendingLink {
  text: string;
  matches: LinkMatch[];
}

export default function NewTicketPage() {
  const { t } = useT();
  const navigate = useNavigate();
  const location = useLocation();
  const [params] = useSearchParams();
  const { toast, toastError } = useToast();
  const projects = useProjects();
  const { isAdmin } = useSession();
  const principals = usePrincipals();
  const linkTypes = useLinkTypes();
  const create = useCreateTicket();

  const [project, setProject] = useState(params.get("project") ?? "");
  const [title, setTitle] = useState("");
  const [kind, setKind] = useState<Kind>("task");
  const [priority, setPriority] = useState<Priority>("normal");
  const [status, setStatus] = useState<Status>("planned");
  const [assignee, setAssignee] = useState("");
  const [milestone, setMilestone] = useState("");
  const [body, setBody] = useState<RichDoc | null>(null);
  /* CL-369: a new ticket's Description starts EMPTY. The editor's Templates menu lists the templates, those that fit the project type and the ticket's kind first (CL-294: the
     type names its own template); picking one adds its sections after what was typed, never over it. */
  const projectTypes = useProjectTypes();
  const typeId = (projects.data?.projects ?? []).find((p) => p.slug === project)?.type ?? null;
  const ownTemplate = projectTypes.find((x) => x.id === typeId)?.ticketTemplate ?? null;
  const allTemplates = useTicketTemplates().data?.templates;
  /* CL-369 part 2: the template the project's type assigns to this kind (or its default) leads the menu, marked as the project's choice; the Description still starts empty and nothing is inserted unasked. */
  const assigned = useResolvedTemplate(project, kind).data?.template?.name ?? null;
  const templates = useMemo(() => editorTemplates(allTemplates ?? [], kind, ownTemplate, assigned), [allTemplates, kind, ownTemplate, assigned]);
  /* CL-373 a: the template last chosen in the menu; the ticket carries its name only while the description still has its sections. */
  const [usedKey, setUsedKey] = useState<string | null>(null);
  const usedTemplate = usedKey !== null && templateKept(body?.doc, templates.find((x) => x.key === usedKey)) ? usedKey : null;
  const [uploading, setUploading] = useState(false);
  /* CL-474: under 40rem the same state is drawn by mobile/pages/NewTicketPhone (the layout is picked when the page opens: mobile/layout.ts). */
  const phone = usePageLayout();
  const [linkText, setLinkText] = useState("");
  const [links, setLinks] = useState<PendingLink[]>([]);
  /* The Advanced accordion (CL-115): edits on top of the project's rules; what differs from the project is the ticket's override. */
  const [ruleEdits, setRuleEdits] = useState<Values>({});
  const [advancedOpen, setAdvancedOpen] = useState(false);
  /* Create another (CL-203): after a create the form stays with the same settings; only what belongs to the one ticket is cleared. The editor
     is controlled, so a null body empties it; `titleRef` takes the focus back. */
  const [another, setAnother] = useState(readAnother);
  const titleRef = useRef<HTMLInputElement>(null);

  const list = projects.data?.projects ?? [];
  const people = (principals.data?.principals ?? []).filter((p) => p.kind !== "system");
  const chosen = list.find((p) => p.slug === project);
  /* A milestone makes a prepared ticket (held): it starts in Backlog and no agent is told until the hand-off. */
  const milestonesOn = useMilestonesEnabled(project);
  const milestones = useMilestoneOptions(project, milestonesOn).data ?? [];
  const held = milestonesOn && milestone !== "" && milestones.some((m) => m.id === milestone);

  const projectRules = useProjectRules(project);
  const ruleList = projectRules.data?.available ? projectRules.data.rules : [];
  const projectValues = valuesOf(ruleList);
  const ruleValues = { ...projectValues, ...ruleEdits };
  const overridden = changedKeys(ruleList, projectValues, ruleValues);
  const ruleProblems = draftProblems(ruleList, ruleValues);
  const overrideBlocked = overridden.some((k) => k in ruleProblems);

  async function addLink() {
    const text = linkText.trim();
    if (!text) return;
    try {
      const { matches } = await detectLinks(text);
      if (matches.length === 0) return toast(t("ticket.links.none"));
      setLinks((cur) => [...cur, { text, matches }]);
      setLinkText("");
    } catch (e) {
      /* Detection is only a preview here: a plain URL is still kept and the server detects it on create. */
      if (/^https?:\/\/\S+$/i.test(text)) {
        setLinks((cur) => [...cur, { text, matches: [] }]);
        setLinkText("");
      } else toastError(e);
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (create.isPending || uploading || !title.trim() || overrideBlocked) return;
    if (!chosen) return toast(t("ticket.new.needProject"));
    create.mutate(
      {
        project,
        title: title.trim(),
        kind,
        priority,
        status: held ? "backlog" : status,
        ...(held ? { milestoneId: milestone, held: true } : {}),
        ...(assignee ? { assigneeId: assignee } : {}),
        ...(overridden.length > 0 ? { ruleOverrides: Object.fromEntries(ruleList.filter((r) => overridden.includes(r.key)).map((r) => [r.key, wireValue(r, ruleValues[r.key])])) } : {}),
        ...(isEmptyDoc(body) ? {} : { body }),
        ...(usedTemplate !== null && !isEmptyDoc(body) ? { template: usedTemplate } : {}),
        /* One target per detected match (its own span), never the whole pasted line. */
        ...(links.length > 0
          ? { links: links.flatMap((l) => (l.matches.length > 0 ? l.matches.map((m) => ({ text: l.text.slice(m.start, m.end) })) : [{ text: l.text }])) }
          : {}),
      },
      {
        onSuccess: (res) => {
          if (!another) return navigate(`/t/${res.ticket.key}`);
          const key = res.ticket.key;
          toast(t("ticket.new.created", { key }), res.ticket.title, { label: t("ticket.new.open", { key }), to: `/t/${key}` });
          /* Cleared: the title, the description and the links (they belong to the one ticket; pasting them again is cheap, attaching them
             to a second ticket by mistake is not). Kept: project, kind, priority, status, assignee, milestone and the rule overrides. */
          setTitle("");
          setBody(null);
          setUsedKey(null);
          setLinks([]);
          setLinkText("");
          titleRef.current?.focus();
        },
        onError: (e) => {
          /* The server refused one override: name the rule and open the accordion where it can be fixed. */
          const field = e instanceof ApiError && e.code === "validation_error" ? (e.detail as { field?: unknown } | null)?.field : null;
          const rule = typeof field === "string" ? ruleList.find((r) => r.key === field) : undefined;
          if (rule) {
            setAdvancedOpen(true);
            toast(t("common.error"), t("rules.advanced.refused", { rule: rule.label }));
          } else toastError(e);
        },
      },
    );
  }

  // Do not strand a new install in a form whose required project picker has no choices.
  // Cached choices remain usable during a failed background refresh; typed ticket fields stay in state.
  if (!projects.data || list.length === 0)
    return (
      <main className={phone ? "phone-page" : "page"} data-testid="page-newticket">
        <h1 className="page-title">{t("ticket.new.title")}</h1>
        <Card>
          {projects.isPending ? <Card.State role="status">{t("common.loading")}</Card.State> : projects.isError ? (
            <Card.Body role="alert" className="stack">
              <p>{t("ticket.new.projectsError")}</p>
              <Button onClick={() => void projects.refetch()} disabled={projects.isFetching}>{t("board.retry")}</Button>
            </Card.Body>
          ) : (
            <Card.Body className="stack">
              <p>{t(isAdmin ? "ticket.new.noProjectsAdmin" : "ticket.new.noProjectsMember")}</p>
              {isAdmin ? <Button variant="primary" to="/settings/projects/new">{t("ticket.new.createProject")}</Button> : null}
            </Card.Body>
          )}
          <Card.Footer><Button variant="ghost" to="/">{t("ticket.new.cancel")}</Button></Card.Footer>
        </Card>
      </main>
    );

  if (phone)
    return (
      <NewTicketPhone
        submit={submit}
        cancel={() => (location.key !== "default" ? navigate(-1) : navigate(project ? `/p/${project}` : "/"))}
        pending={create.isPending}
        uploading={uploading}
        projects={list}
        project={project}
        onProject={(slug) => {
          setProject(slug);
          setMilestone("");
          setRuleEdits({});
        }}
        title={title}
        setTitle={setTitle}
        titleRef={titleRef}
        kind={kind}
        setKind={setKind}
        priority={priority}
        setPriority={setPriority}
        status={status}
        setStatus={setStatus}
        held={held}
        assignee={assignee}
        setAssignee={setAssignee}
        people={people}
        milestonesOn={milestonesOn}
        milestone={milestone}
        setMilestone={setMilestone}
        milestones={milestones}
        body={body}
        setBody={setBody}
        templates={templates}
        onTemplate={setUsedKey}
        onUploadingChange={setUploading}
        linkText={linkText}
        setLinkText={setLinkText}
        addLink={() => void addLink()}
        links={links}
        removeLink={(i) => setLinks((cur) => cur.filter((_, j) => j !== i))}
        linkTypes={linkTypes.data?.types}
        ruleList={ruleList}
        ruleValues={ruleValues}
        projectValues={projectValues}
        overriddenCount={overridden.length}
        onRuleChange={(key, value) => setRuleEdits((cur) => ({ ...cur, [key]: value }))}
        advancedOpen={advancedOpen}
        setAdvancedOpen={setAdvancedOpen}
        overrideBlockedText={overrideBlocked ? t("rules.advanced.blocked", { rules: ruleList.filter((r) => overridden.includes(r.key) && r.key in ruleProblems).map((r) => r.label).join(", ") }) : null}
        another={another}
        onAnother={(on) => {
          setAnother(on);
          writeAnother(on);
        }}
      />
    );

  return (
    <main className="page new-ticket" data-testid="page-newticket">
      <header className="page-header">
        <div>
          <h1 className="page-title">{t("ticket.new.title")}</h1>
          <p className="page-sub">{t("ticket.new.sub")}</p>
        </div>
      </header>
      <Card as="form" onSubmit={submit}>
        <Card.Body className="stack">
          <div className="nt-side stack">
          <div className="form-row">
            <Field control="select" label={t("ticket.new.project")} id="nt-project" required value={project} onChange={(e) => {
                setProject(e.target.value);
                setMilestone("");
                setRuleEdits({});
              }}>
              <option value="">{t("ticket.new.projectPlaceholder")}</option>
              {list.map((p) => (
                <option key={p.slug} value={p.slug}>{p.name}</option>
              ))}
            </Field>
            <Field control="select" label={t("ticket.new.kind")} id="nt-kind" value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
              {KINDS.map((k) => (
                <option key={k} value={k}>{t(`kind.${k}`)}</option>
              ))}
            </Field>
            <Field control="select" label={t("ticket.new.priority")} id="nt-priority" value={priority} onChange={(e) => setPriority(e.target.value as Priority)}>
              {PRIORITIES.map((p) => (
                <option key={p} value={p}>{t(`priority.${p}`)}</option>
              ))}
            </Field>
            <Field control="select" label={t("ticket.new.status")} id="nt-status" value={held ? "backlog" : status} disabled={held} onChange={(e) => setStatus(e.target.value as Status)}>
              {STATUSES.map((s) => (
                <option key={s} value={s}>{t(`status.${s}`)}</option>
              ))}
            </Field>
          </div>

          {milestonesOn ? (
            <Field
              control="select"
              label={t("ticket.new.milestone")}
              id="nt-milestone"
              value={milestone}
              hint={held ? t("ticket.new.milestoneHint") : undefined}
              onChange={(e) => setMilestone(e.target.value)}
            >
              <option value="">{t("ticket.new.milestoneNone")}</option>
              {milestones.map((m) => (
                <option key={m.id} value={m.id}>{`${m.key} · ${m.title}`}</option>
              ))}
            </Field>
          ) : null}

          <div className="form-row assignee-row">
            <Field control="select" label={t("ticket.new.assignee")} id="nt-assignee" value={assignee} onChange={(e) => setAssignee(e.target.value)}>
              <option value="">{t("ticket.new.assigneeDefault")}</option>
              {people.map((p) => (
                <option key={p.id} value={p.id}>{p.displayName}</option>
              ))}
            </Field>
            {chosen?.lead ? (
              <div className="form-row-action">
                <Button data-testid="assign-lead" onClick={() => setAssignee(chosen.lead.id)}>
                  {t("ticket.new.assignLead", { lead: chosen.lead.displayName })}
                </Button>
              </div>
            ) : null}
          </div>

          </div>

          <div className="nt-main stack">
          <Field
            label={t("ticket.new.titleLabel")}
            id="nt-title"
            ref={titleRef}
            required
            maxLength={200}
            value={title}
            placeholder={t("ticket.new.titlePlaceholder")}
            onChange={(e) => setTitle(e.target.value)}
          />

          <Field control="custom" labelId="nt-body-label" label={t("ticket.new.body")}>
            <div className="editor">
              <div className="editor-content" role="group" aria-labelledby="nt-body-label">
                <RichTextEditor profile="ticket" value={body} onChange={setBody} onTemplate={setUsedKey} placeholder={t("ticket.new.bodyPlaceholder")} templates={templates} onUploadingChange={setUploading} />
              </div>
            </div>
          </Field>

          <Field control="custom">
            <div className="link-add link-add-labelled">
              <Field
                className="grow"
                size="sm"
                label={t("ticket.new.links")}
                id="nt-link"
                value={linkText}
                placeholder={t("ticket.links.placeholder")}
                onChange={(e) => setLinkText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void addLink();
                  }
                }}
              />
              <Button size="sm" disabled={!linkText.trim()} onClick={() => void addLink()}>{t("ticket.links.addButton")}</Button>
            </div>
            <span className="hint">{t("ticket.new.linksHint")}</span>
            {links.length > 0 ? (
              <ul className="new-links link-list" data-testid="new-links">
                {links.map((l, i) => (
                  <li key={`${l.text}-${i}`} className="new-link">
                    {l.matches.length === 0 ? <Chip.Link type="url" title={l.text} /> : null}
                    {l.matches.map((m) => (
                      <TicketLinkChip key={`${m.type}-${m.ref}`} link={{ type: m.type, ref: m.ref, url: m.url, title: null, status: null }} types={linkTypes.data?.types} />
                    ))}
                    <Button
                      variant="ghost"
                      size="sm"
                      iconOnly
                      icon={<Icon name="x" size="sm" />}
                      aria-label={t("ticket.new.removeLink", { text: l.text })}
                      onClick={() => setLinks((cur) => cur.filter((_, j) => j !== i))}
                    />
                  </li>
                ))}
              </ul>
            ) : null}
          </Field>

          </div>

          {ruleList.length > 0 ? (
            <AdvancedRules rules={ruleList} values={ruleValues} projectValues={projectValues} count={overridden.length} open={advancedOpen} onOpenChange={setAdvancedOpen} onChange={(key, value) => setRuleEdits((cur) => ({ ...cur, [key]: value }))} />
          ) : null}
        </Card.Body>
        <Card.Footer>
          <span className="cluster">
            <Button variant="ghost" size="sm" onClick={() => (location.key !== "default" ? navigate(-1) : navigate(project ? `/p/${project}` : "/"))}>{t("ticket.new.cancel")}</Button>
            {overrideBlocked ? (
              <span className="hint" role="status" data-testid="advanced-blocked">
                {t("rules.advanced.blocked", { rules: ruleList.filter((r) => overridden.includes(r.key) && r.key in ruleProblems).map((r) => r.label).join(", ") })}
              </span>
            ) : null}
            <Field
              control="checkbox"
              label={t("ticket.new.another")}
              id="nt-another"
              checked={another}
              onChange={(e) => {
                setAnother(e.target.checked);
                writeAnother(e.target.checked);
              }}
            />
            <MissingHint checks={ticketChecks(title, uploading)} />
            <Button variant="primary" size="sm" type="submit" disabled={create.isPending || uploading || !title.trim() || !chosen || overrideBlocked}>
              {t(create.isPending ? "ticket.new.creating" : "ticket.new.create")}
            </Button>
          </span>
        </Card.Footer>
      </Card>
    </main>
  );
}
