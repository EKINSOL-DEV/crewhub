/* /settings/projects/new (admin): the New project wizard (CL-79a). Three steps in one Card (`card-wizard`): Project (name, key, slug, root folder),
   Lead agent (an EXISTING lead agent: CL-233, CLI first, a new agent is made on the machine with `crewhub lead new`), Confirm. Creating the project is
   ONE request (POST /api/projects with `leadId` and the optional `rootFolder`): it makes the whole project or nothing. Errors of a step appear after
   Continue; the key is checked live as it is typed.
   Only primitives and their variants: Card (wizard, notice), Chip (Step, Check, Person), Field, Button (primary). */
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { projectSetupLink } from "../components/onboarding/projectLinks";
import { maybeSaved } from "../api/client";
import { useAgents } from "../api/agents";
import { isLiveLead, type AgentOut, type ProjectDraftsOut, type ProjectOut } from "../api/types";
import { useBubblesFeature } from "../api/dm";
import { Icon } from "../components/Icon";
import { FormActions } from "../mobile/flow";
import { Button, Card, Chip, Field } from "../components/primitives";
import { Crumbs } from "../components/Crumbs";
import AdminOnly from "../components/settings/AdminOnly";
import { newProjectCrumbs } from "../components/settings/settingsCrumbs";
import { NewLeadBlock } from "../components/settings/projects/NewLead";
import { WebLeadBlock, WebLeadDone, WebLeadPlan, type WebLeadChoice } from "../components/settings/projects/WebLead";
import { startRefusal } from "../api/desktopAssistant";
import { useCreateServerLead, useServerLeadPlan, type ServerLeadBody } from "../api/serverLead";
import { useTypeDrafts } from "../api/automations";
import { useProjectTypes } from "../api/projectTypes";
import { useCreateProject, useKeyCheck } from "../api/projects";
import { outsideHome, rootValue, usualPlace } from "../components/settings/projects/folders";
import { StartStatus } from "../components/settings/projects/StartStatus";
import { FolderChecks } from "../components/settings/projects/FolderChecks";
import { continueIsPrimary, createFailure, slugFromName, startRepoOf, stepOneOk, stepOneProblems, type CreateFailure, type StartKind, type Step } from "../components/settings/projects/wizard";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { NewProjectBar } from "../mobile/pages/ProjectNew";

type Phase = Step | "done";
type Outcome = { project: ProjectOut; drafts: ProjectDraftsOut | null };

const STEPS: { n: Step; label: string }[] = [
  { n: 1, label: "wizard.step.project" },
  { n: 2, label: "wizard.step.lead" },
  { n: 3, label: "wizard.step.confirm" },
];

export default function SettingsProjectNewPage() {
  const { t } = useT();
  const [params, setParams] = useSearchParams();
  const fromSetup = params.get("from") === "setup";
  const selected = params.get("project");
  const phone = usePageLayout(); // CL-474: on a phone the app bar names the page (src/mobile/pages/ProjectNew.tsx)
  const [phase, setPhase] = useState<Phase>(1);
  const [name, setName] = useState("");
  const [key, setKey] = useState("");
  const [slug, setSlug] = useState("");
  const [slugTouched, setSlugTouched] = useState(false);
  const [rootTyped, setRoot] = useState("");
  const [rootTouched, setRootTouched] = useState(false); // CL-341: until the person types in it, the root folder is the suggested one
  /* CL-294: the project's type ("" = no type, the default). The list is the server's closed list; without one (an older server) the select is not shown. */
  const [type, setType] = useState("");
  const types = useProjectTypes();
  /* CL-437: "Use the <type> rule template?": asked after the type is chosen, only for a type that has a draft set; the default is no. */
  const typeDrafts = useTypeDrafts(type);
  const [useRules, setUseRules] = useState(false);
  const askRules = typeDrafts.length > 0;
  const typeLabel = types.find((x) => x.id === type)?.label ?? type;
  const [leadId, setLeadId] = useState("");
  /* CL-500: "Start from": an empty project (default) or a GitHub repo, cloned into the root folder by `crewhub project checkout <slug>` after the project exists. */
  const [from, setFrom] = useState<StartKind>("empty");
  const [repoTyped, setRepoTyped] = useState("");
  const [branchTyped, setBranchTyped] = useState("");
  const [tried, setTried] = useState<{ 1: boolean; 2: boolean }>({ 1: false, 2: false });
  const [failure, setFailure] = useState<CreateFailure | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [continueWhenChecked, setContinueWhenChecked] = useState(false);
  const formRef = useRef<HTMLFormElement>(null);
  const focusAfter = useRef<string | null>(null); // the id to focus once the next phase is on screen
  const mounted = useRef(false);
  const submitting = useRef(false);
  const check = useKeyCheck(key);
  const agents = useAgents();
  /* CL-283: the home the server validates folders with, for an admin only (an older server or a member: null, and this screen is as it was). */
  const home = agents.data?.agentHome ?? null;
  const root = rootValue(rootTyped, rootTouched, home, slug);
  const create = useCreateProject();
  const leads = (agents.data?.agents ?? []).filter((a) => isLiveLead(a));
  /* CL-281 B: "Need a new lead? Ask your assistant." The assistant is the agent that holds the crewhub lead role (the admin's /api/agents carries the flag); the chat must be on. */
  const chatOn = useBubblesFeature(true).data === true;
  const assistant = leads.find((a) => (a as AgentOut & { isCrewhubLead?: boolean }).isCrewhubLead) ?? null;
  /* CL-291: the lead step is ONE ordered block: 1 pick a lead that exists, else 2 make one (NewLeadBlock). With leads, the making is folded behind a button. */
  const [making, setMaking] = useState(false);
  /* CL-530 part 2: "Make a new lead and start it on this computer": the lead and the project are made together by ONE click on the server's plan card (POST /api/leads), this computer's host watch starts the lead. */
  const [web, setWeb] = useState(false);
  const [webChoice, setWebChoice] = useState<WebLeadChoice | null>(null);
  const [webOutcome, setWebOutcome] = useState<{ slug: string; name: string; lead: string; repo: boolean } | null>(null);
  const serverPlan = useServerLeadPlan();
  const serverCreate = useCreateServerLead();
  const [readyName, setReadyName] = useState<string | null>(null); // the lead the block made and found: "<name> is ready: Continue"
  const lead = leads.find((a) => a.id === leadId);
  const busy = create.isPending || serverCreate.isPending;
  const problems = stepOneProblems({ name, key, slug, root, from, repo: repoTyped, branch: branchTyped }, check.result);
  const startRepo = from === "repo" ? startRepoOf(repoTyped) : null; // owner/name in its normal form (a pasted github.com address is taken)
  const current: Step = phase === "done" ? 3 : phase;

  /* Every change of step clears an old failure (it described a request that is over) and moves focus to where the new step
     starts: the field a failure sends you back to, else the first field, else the heading. A removed button must never leave
     focus on the page. */
  function go(to: Phase, focusId?: string) {
    setFailure(null);
    focusAfter.current = focusId ?? null;
    setPhase(to);
  }
  useEffect(() => {
    if (!mounted.current) {
      mounted.current = true;
      return;
    }
    const root = formRef.current;
    if (!root) return;
    const wanted = focusAfter.current ?? (phase === 1 ? "p-name" : phase === 2 ? "l-ex" : "wizard-title");
    focusAfter.current = null;
    const target = root.querySelector<HTMLElement>(`#${wanted}`) ?? root.querySelector<HTMLElement>("#wizard-title");
    if (!target) return;
    if (!target.matches("input, select, textarea, button, a[href]")) target.tabIndex = -1;
    target.focus();
  }, [phase]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (phase === 3 && !lead && !web && !agents.isPending) go(2, "l-ex"); // the chosen lead is gone (the agents changed): ask again
  }, [phase, lead, web, agents.isPending]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (phase === 3 && web && webChoice) serverPlan.mutate(webBody(webChoice)); // the server's card for exactly what the click will make (nothing is written)
  }, [phase, web, webChoice]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (continueWhenChecked && !check.pending) {
      setContinueWhenChecked(false);
      continueFrom1();
    }
  }, [continueWhenChecked, check.pending]); // eslint-disable-line react-hooks/exhaustive-deps

  function onName(value: string) {
    setName(value);
    if (!slugTouched) setSlug(slugFromName(value));
  }
  function continueFrom1() {
    setTried((v) => ({ ...v, 1: true }));
    if (check.pending) return setContinueWhenChecked(true); // Enter while the key is being checked: go on when it is
    if (stepOneOk(problems)) return go(2);
    const first = problems.name ? "p-name" : problems.key ? "p-key" : problems.slug ? "p-slug" : problems.repo ? "p-repo" : problems.branch ? "p-branch" : "p-root";
    document.getElementById(first)?.focus();
  }
  function webBody(choice: WebLeadChoice): ServerLeadBody {
    return {
      projectName: name.trim(), projectKey: key, projectSlug: slug, ...(type !== "" ? { projectType: type } : {}), rootFolder: root.trim(), leadName: choice.leadName, kind: "claude", model: choice.model,
      ...(choice.effort !== "" ? { effort: choice.effort } : {}), folder: root.trim(), session: choice.session, where: "space", accountId: choice.accountId,
      ...(startRepo ? { startFrom: { repo: startRepo, ...(branchTyped.trim() !== "" ? { branch: branchTyped.trim() } : {}) } } : {}), ...(askRules && useRules ? { installDrafts: true } : {}),
    };
  }
  function continueFrom2() {
    setTried((v) => ({ ...v, 2: true }));
    if (web && webChoice) go(3);
    else if (web) document.getElementById("w-name")?.focus();
    else if (lead) go(3);
    else document.getElementById("l-ex")?.focus();
  }
  function created(project: string) {
    go("done");
    // On reload the creation response is gone. Resume setup with the saved project.
    if (fromSetup) setParams({ from: "setup", project, created: "1" }, { replace: true });
  }
  async function submitWeb() {
    if (!webChoice || !serverPlan.data || serverPlan.data.problems.length > 0 || submitting.current) return;
    submitting.current = true;
    setFailure(null);
    try {
      const made = await serverCreate.mutateAsync({ ...webBody(webChoice), planDigest: serverPlan.data.digest });
      setWebOutcome({ slug: made.projectSlug, name: name.trim(), lead: made.lead, repo: startRepo !== null });
      created(made.projectSlug);
    } catch (error) {
      setFailure(createFailure(error));
    } finally {
      submitting.current = false;
    }
  }
  async function submit() {
    if (web) return submitWeb();
    if (!lead || submitting.current) return;
    submitting.current = true;
    setFailure(null);
    try {
      const res = await create.mutateAsync({ slug, key, name: name.trim(), ...(root.trim() !== "" ? { rootFolder: root.trim() } : {}), ...(type !== "" ? { type } : {}), ...(askRules && useRules ? { installDrafts: true } : {}), ...(startRepo ? { startFrom: { repo: startRepo, ...(branchTyped.trim() !== "" ? { branch: branchTyped.trim() } : {}) } } : {}), leadId: lead.id });
      setOutcome({ project: res.project, drafts: res.drafts ?? null });
      created(res.project.slug);
    } catch (error) {
      setFailure(createFailure(error));
    } finally {
      submitting.current = false;
    }
  }
  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (busy || submitting.current) return;
    if (phase === 1) continueFrom1();
    else if (phase === 2) continueFrom2();
    else if (phase === 3) void submit();
  }
  function startOver() {
    go(1); setName(""); setKey(""); setSlug(""); setSlugTouched(false); setRoot(""); setRootTouched(false); setLeadId(""); setType(""); setUseRules(false); setFrom("empty"); setRepoTyped(""); setBranchTyped(""); setWeb(false); setWebChoice(null); setWebOutcome(null);
    setTried({ 1: false, 2: false }); setOutcome(null);
  }

  const keyHint = key === "" || problems.key === "required" ? t("wizard.key.hint") : check.pending ? t("wizard.key.checking") : check.result && problems.key === null ? t("wizard.key.ok", { key }) : t("wizard.key.hint");
  const keyError = tried[1] && problems.key ? t(`wizard.key.${problems.key}`, { key }) : undefined;
  const slugError = tried[1] && problems.slug ? t(`wizard.slug.${problems.slug === "bad" ? "bad" : "reserved"}`, { slug }) : undefined;

  const stepState = (n: Step) => (phase === "done" || n < current ? "done" : n === current ? "current" : "pending");
  const chips = (
    <ol className="chip-steps" aria-label={t("wizard.steps")}>
      {STEPS.map(({ n, label }) => (
        <li key={n}>
          <Chip.Step state={stepState(n)} number={n} onSelect={phase !== "done" && !busy && n < current ? () => go(n) : undefined}>
            {t(label)}
          </Chip.Step>
        </li>
      ))}
    </ol>
  );
  const title = phase === "done" ? t("wizard.step.done") : t(STEPS[current - 1].label);

  if (fromSetup && phase !== "done" && selected && params.get("created") === "1") {
    return <Navigate to={projectSetupLink(selected)} replace />;
  }
  return (
    <AdminOnly>
      <section className="projects-page" data-testid="new-project-wizard" aria-label={t("wizard.title")}>
        {phone ? <NewProjectBar /> : (
          <header className="page-header">
            <div>
              <Crumbs items={newProjectCrumbs(t)} />
              <h1 className="page-title">{t("wizard.title")}</h1>
              <p className="page-sub">{t("wizard.sub")}</p>
            </div>
          </header>
        )}
        <Card as="form" ref={formRef} variant="wizard" aria-labelledby="wizard-title" onSubmit={onSubmit} noValidate data-phase={phase}>
          <Card.Header
            titleId="wizard-title"
            titleClassName="wizard-title"
            title={
              <>
                <span>{title}</span>
                {phase === "done" ? null : <span className="wizard-count">{t("wizard.count", { n: current, total: 3 })}</span>}
              </>
            }
          >
            {chips}
          </Card.Header>

          {phase === 1 ? (
            <div className="wizard-body">
              <Field label={t("wizard.name")} id="p-name" autoComplete="off" spellCheck={false} maxLength={80} autoFocus placeholder={t("wizard.name.placeholder")} value={name} onChange={(e) => onName(e.target.value)} error={tried[1] && problems.name ? t("wizard.name.required") : undefined} />
              <div className="form-row">
                <Field label={t("wizard.key")} id="p-key" autoComplete="off" spellCheck={false} maxLength={8} placeholder={t("wizard.key.placeholder")} value={key} onChange={(e) => setKey(e.target.value.toUpperCase())} hint={keyHint} error={keyError} />
                <Field label={t("wizard.slug")} id="p-slug" autoComplete="off" spellCheck={false} maxLength={64} placeholder={t("wizard.slug.placeholder")} value={slug} onChange={(e) => { setSlugTouched(true); setSlug(e.target.value); }} hint={t("wizard.slug.hint")} error={slugError} />
              </div>
              {types.length > 0 ? (
                <Field control="select" label={t("project.type.label")} id="p-type" value={type} onChange={(e) => setType(e.target.value)} hint={types.find((x) => x.id === type)?.explainer}>
                  <option value="">{t("project.type.none")}</option>
                  {types.some((x) => x.source === "made") ? (
                    <>
                      <optgroup label={t("wizard.type.yours")}>{types.filter((x) => x.source === "made").map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}</optgroup>
                      <optgroup label={t("wizard.type.builtin")}>{types.filter((x) => x.source !== "made").map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}</optgroup>
                    </>
                  ) : types.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
                </Field>
              ) : null}
              {askRules ? (
                <div className="wizard-group" data-testid="rule-template">
                  <Field control="checkbox" id="p-rules" label={t("wizard.rules.question", { type: typeLabel })} checked={useRules} onChange={(e) => setUseRules(e.target.checked)} hint={t("wizard.rules.hint", { count: typeDrafts.length })} />
                  <Card className="block" aria-label={t("wizard.rules.list", { type: typeLabel })}>
                    <Card.Body>
                      <ul className="list">{typeDrafts.map((d) => <li key={d.name}>{d.name}</li>)}</ul>
                    </Card.Body>
                  </Card>
                </div>
              ) : null}
              <div className="wizard-group" data-testid="start-from">
                <Field control="select" label={t("wizard.start")} id="p-start" value={from} onChange={(e) => setFrom(e.target.value as StartKind)} hint={from === "repo" ? t("wizard.start.hint") : undefined}>
                  <option value="empty">{t("wizard.start.empty")}</option>
                  <option value="repo">{t("wizard.start.repo")}</option>
                </Field>
                {from === "repo" ? (
                  <div className="form-row">
                    <Field label={t("wizard.start.repo.label")} id="p-repo" autoComplete="off" spellCheck={false} maxLength={141} placeholder={t("wizard.start.repo.placeholder")} value={repoTyped} onChange={(e) => setRepoTyped(e.target.value)} hint={t("wizard.start.repo.hint")} error={tried[1] && problems.repo ? t(`wizard.start.repo.${problems.repo}`) : undefined} />
                    <Field label={t("wizard.start.branch.label")} id="p-branch" autoComplete="off" spellCheck={false} maxLength={200} placeholder={t("wizard.start.branch.placeholder")} value={branchTyped} onChange={(e) => setBranchTyped(e.target.value)} hint={t("wizard.start.branch.hint")} error={tried[1] && problems.branch ? t("wizard.start.branch.bad") : undefined} />
                  </div>
                ) : null}
              </div>
              <div className="wizard-group">
                <Field label={t("wizard.root")} id="p-root" autoComplete="off" spellCheck={false} maxLength={512} placeholder={home ? usualPlace(home, slug) : t("wizard.root.placeholder")} value={root} onChange={(e) => { setRootTouched(true); setRoot(e.target.value); }} hint={home ? (outsideHome(root.trim(), home) ? t("wizard.root.outside", { home }) : t("wizard.root.hintHome", { home, path: usualPlace(home, slug) })) : t("wizard.root.hint")} error={tried[1] && problems.root ? (home ? t("wizard.root.badHome", { home, path: usualPlace(home, slug) }) : t("wizard.root.bad")) : tried[1] && problems.rootRequired ? t("wizard.start.rootRequired") : undefined} />
                {root.trim() !== "" && !problems.root ? <div className="chip-row"><Chip.Check state="unknown">{t("chip.check.afterCreate")}</Chip.Check></div> : null}
              </div>
            </div>
          ) : null}

          {phase === 2 ? (
            <div className="wizard-body">
              {agents.isPending ? (
                <p role="status" className="wizard-lead">{t("wizard.lead.loading")}</p>
              ) : agents.isError ? (
                <Card variant="notice" state="attention" role="alert">
                  <Card.Body>
                    <p className="notice-text"><span className="notice-title"><Icon name="alert" size="sm" />{t("wizard.lead.loadError")}</span></p>
                    <div className="notice-actions"><Button size="sm" onClick={() => void agents.refetch()}>{t("wizard.lead.retry")}</Button></div>
                  </Card.Body>
                </Card>
              ) : (
                <>
                  {readyName !== null && leadId === readyName ? <div role="status" data-testid="new-lead-ready"><Chip.Check state="ok">{t("newlead.ready", { name: readyName })}</Chip.Check></div> : null}
                  {leads.length > 0 && !web ? (
                    <>
                      <Field control="select" label={t("wizard.lead.agent")} id="l-ex" value={leadId} onChange={(e) => setLeadId(e.target.value)} hint={t("wizard.lead.hint")} error={tried[2] && !lead ? t("wizard.lead.required") : undefined}>
                        <option value="">{t("wizard.lead.choose")}</option>
                        {leads.map((a) => <option key={a.id} value={a.id}>{a.displayName}</option>)}
                      </Field>
                      {lead ? (
                        <div className="chip-row">
                          <Chip.Person person={{ kind: "agent", displayName: lead.displayName }} />
                          <span className="hint">{t("wizard.lead.session", { session: lead.herdrSession })}</span>
                        </div>
                      ) : null}
                      <div>
                        <Button size="sm" variant="ghost" expanded={making} aria-controls="new-lead" onClick={() => setMaking(!making)}>{t(making ? "newlead.insteadHide" : "newlead.instead")}</Button>
                      </div>
                    </>
                  ) : null}
                  <div>
                    <Button size="sm" variant="ghost" expanded={web} aria-controls="web-lead" onClick={() => { setWeb(!web); if (!web) setMaking(false); }}>{t(web ? "wizard.web.optionHide" : "wizard.web.option")}</Button>
                  </div>
                  {web ? <><p className="hint">{t("wizard.web.intro")}</p><WebLeadBlock slug={slug} agents={agents.data?.agents ?? []} onChange={setWebChoice} /></> : null}
                  {!web && (leads.length === 0 || making) ? (
                    <NewLeadBlock slug={slug} root={root} home={home} agents={agents.data?.agents ?? []} assistant={assistant} chatOn={chatOn} refetch={() => agents.refetch()} onReady={(id) => { setLeadId(id); setReadyName(id); setMaking(false); }} />
                  ) : null}
                </>
              )}
            </div>
          ) : null}

          {phase === 3 && web && webChoice ? (
            <fieldset disabled={busy} aria-busy={busy || undefined}>
              <div className="wizard-body">
                {failure ? <FailureNotice failure={failure} keyName={key} slug={slug} agent={webChoice.leadName} home={home} onBack={(to, id) => go(to, id)} /> : <p className="wizard-lead">{t("wizard.confirm.lead")}</p>}
                {startRepo && !failure ? <p className="wizard-lead" data-testid="start-confirm">{t("wizard.start.confirm", { repo: startRepo, root: root.trim(), slug })}</p> : null}
                <dl className="wizard-facts">
                  <div><dt>{t("wizard.fact.project")}</dt><dd>{name.trim()} <Chip>{key}</Chip></dd></div>
                  <div><dt>{t("wizard.fact.slug")}</dt><dd><span className="mono">{slug}</span></dd></div>
                  <div><dt>{t("wizard.fact.root")}</dt><dd><span className="mono">{root.trim()}</span></dd></div>
                  {startRepo ? <div><dt>{t("wizard.start.fact")}</dt><dd><span className="mono">github.com/{startRepo}</span>{branchTyped.trim() !== "" ? <> <Chip>{t("wizard.start.fact.branch", { branch: branchTyped.trim() })}</Chip></> : null}</dd></div> : null}
                  <div><dt>{t("wizard.fact.lead")}</dt><dd><Chip.Person person={{ kind: "agent", displayName: webChoice.leadName }}>{webChoice.leadName}</Chip.Person></dd></div>
                  <div><dt>{t("wizard.web.fact.session")}</dt><dd><span className="mono">{webChoice.session}</span></dd></div>
                  <div><dt>{t("wizard.web.fact.model")}</dt><dd><span className="mono">{webChoice.model}</span>{webChoice.effort !== "" ? <> <Chip>{webChoice.effort}</Chip></> : null}</dd></div>
                </dl>
                <WebLeadPlan plan={serverPlan.data ?? null} error={serverPlan.isError} sentence={planSentence(serverPlan.error)} />
                <div className="wizard-group">
                  <span className="label">{t("wizard.next")}</span>
                  <div role="status">
                    <ul className="checklist-items">
                      <li data-state={busy ? "busy" : "pending"}>
                        {busy ? <span className="spinner" aria-hidden="true" /> : <Icon name="ring" />}
                        <span><span className="sr-only">{t(busy ? "wizard.sr.busy" : "wizard.sr.todo")}</span>{busy ? t("wizard.creating.project") : t("wizard.next.project")}</span>
                      </li>
                      <li data-state="pending"><Icon name="ring" /><span><span className="sr-only">{t("wizard.sr.todo")}</span>{t("wizard.web.next.lead", { agent: webChoice.leadName })}<span className="item-hint">{t("wizard.web.next.leadHint")}</span></span></li>
                      {startRepo ? <li data-state="pending"><Icon name="ring" /><span><span className="sr-only">{t("wizard.sr.todo")}</span>{t("wizard.start.next", { repo: startRepo })}</span></li> : null}
                    </ul>
                  </div>
                </div>
              </div>
            </fieldset>
          ) : null}

          {phase === 3 && lead && !web ? (
            <fieldset disabled={busy} aria-busy={busy || undefined}>
              <div className="wizard-body">
                {failure ? <FailureNotice failure={failure} keyName={key} slug={slug} agent={lead.displayName} home={home} onBack={(to, id) => go(to, id)} /> : <p className="wizard-lead">{t("wizard.confirm.lead")}</p>}
                {startRepo && !failure ? <p className="wizard-lead" data-testid="start-confirm">{t("wizard.start.confirm", { repo: startRepo, root: root.trim(), slug })}</p> : null}
                <dl className="wizard-facts">
                  <div><dt>{t("wizard.fact.project")}</dt><dd>{name.trim()} <Chip>{key}</Chip></dd></div>
                  <div><dt>{t("wizard.fact.slug")}</dt><dd><span className="mono">{slug}</span></dd></div>
                  <div>
                    <dt>{t("wizard.fact.root")}</dt>
                    <dd>{root.trim() !== "" ? <><span className="mono">{root.trim()}</span> <Chip.Check state="unknown">{t("chip.check.afterCreate")}</Chip.Check></> : <span className="hint">{t("wizard.fact.rootNone")}</span>}</dd>
                  </div>
                  {startRepo ? <div><dt>{t("wizard.start.fact")}</dt><dd><span className="mono">github.com/{startRepo}</span>{branchTyped.trim() !== "" ? <> <Chip>{t("wizard.start.fact.branch", { branch: branchTyped.trim() })}</Chip></> : null}</dd></div> : null}
                  <div><dt>{t("wizard.fact.lead")}</dt><dd><Chip.Person person={{ kind: "agent", displayName: lead.displayName }}>{lead.displayName} <span className="chip-meta">{t("wizard.fact.existing")}</span></Chip.Person></dd></div>
                  {askRules ? <div><dt>{t("wizard.rules.fact")}</dt><dd>{useRules ? t("wizard.rules.yes", { count: typeDrafts.length }) : <span className="hint">{t("wizard.rules.no")}</span>}</dd></div> : null}
                </dl>
                <div className="wizard-group">
                  <span className="label">{t("wizard.next")}</span>
                  <div role="status">
                    <ul className="checklist-items">
                      <li data-state={busy ? "busy" : "pending"}>
                        {busy ? <span className="spinner" aria-hidden="true" /> : <Icon name="ring" />}
                        <span><span className="sr-only">{t(busy ? "wizard.sr.busy" : "wizard.sr.todo")}</span>{busy ? t("wizard.creating.project") : t("wizard.next.project")}{busy ? null : <span className="item-hint">{t("wizard.next.projectHint")}</span>}</span>
                      </li>
                      <li data-state="pending"><Icon name="ring" /><span><span className="sr-only">{t("wizard.sr.todo")}</span>{t("wizard.next.lead", { agent: lead.displayName })}<span className="item-hint">{t("wizard.next.leadHint")}</span></span></li>
                      {startRepo ? <li data-state="pending"><Icon name="ring" /><span><span className="sr-only">{t("wizard.sr.todo")}</span>{t("wizard.start.next", { repo: startRepo })}<span className="item-hint">{t("wizard.start.nextHint", { slug })}</span></span></li> : null}
                    </ul>
                  </div>
                </div>
              </div>
            </fieldset>
          ) : null}

          {phase === "done" && webOutcome ? (
            <div className="wizard-body">
              <p className="wizard-lead" role="status">{t("wizard.done.title", { name: webOutcome.name })}</p>
              <WebLeadDone lead={webOutcome.lead} slug={webOutcome.slug} repo={webOutcome.repo} />
            </div>
          ) : null}

          {phase === "done" && outcome ? (
            <div className="wizard-body">
              <p className="wizard-lead" role="status">{t("wizard.done.title", { name: outcome.project.name })}</p>
              <ul className="checklist-items">
                <li data-state="done"><Icon name="check" /><span><span className="sr-only">{t("wizard.sr.done")}</span>{t("wizard.done.project", { name: outcome.project.name })}</span></li>
                <li data-state="done"><Icon name="check" /><span><span className="sr-only">{t("wizard.sr.done")}</span>{t("wizard.done.lead", { agent: outcome.project.lead.displayName })}</span></li>
                {outcome.project.rootFolder ? <li data-state="done"><Icon name="check" /><span><span className="sr-only">{t("wizard.sr.done")}</span>{t("wizard.done.root")}</span></li> : null}
                {outcome.drafts && outcome.drafts.created.length > 0 ? <li data-state="done"><Icon name="check" /><span><span className="sr-only">{t("wizard.sr.done")}</span>{t("wizard.done.rules", { count: outcome.drafts.created.length })}</span></li> : null}
                {outcome.drafts && (outcome.drafts.labelsCreated ?? []).length > 0 ? <li data-state="done"><Icon name="check" /><span><span className="sr-only">{t("wizard.sr.done")}</span>{t(`wizard.done.labels.${outcome.drafts.labelsCreated.length === 1 ? "one" : "other"}`, { n: outcome.drafts.labelsCreated.length, names: outcome.drafts.labelsCreated.join(", ") })}</span></li> : null}
                {outcome.drafts && outcome.drafts.created.length === 0 && outcome.drafts.skipped.length === 0 ? <li data-state="done"><Icon name="check" /><span><span className="sr-only">{t("wizard.sr.done")}</span>{t("wizard.done.rulesNone")}</span></li> : null}
                {(outcome.drafts?.skipped ?? []).map((s) => <li key={s.name} data-state="failed" data-testid="rule-refused"><Icon name="alert" /><span>{t("wizard.done.rulesRefused", { name: s.name, reason: s.reason })}</span></li>)}
              </ul>
              <StartStatus slug={outcome.project.slug} />
              {fromSetup ? (
                outcome.project.rootFolder ? <FolderChecks slug={outcome.project.slug} id="new-project-folders" setup /> : <p className="hint">{t("onboarding.project.noRoot")}</p>
              ) : (
                <Field control="code" id="assign-lead-command" label={t("wizard.done.assign")} hint={t("wizard.done.assignHint")} value={`crewhub project assign-lead ${outcome.project.slug} <lead>`} />
              )}
            </div>
          ) : null}

          <WizardFooter
            phone={phone}
            setupReturn={fromSetup ? projectSetupLink(selected) : null}
            phase={phase}
            busy={busy}
            hasLead={!!lead}
            web={web}
            hasWebChoice={!!webChoice}
            noLeads={leads.length === 0}
            plan={serverPlan.data}
            openSlug={outcome?.project.slug ?? webOutcome?.slug ?? null}
            onBack={() => go((Number(phase) - 1) as Step)}
            onAnother={startOver}
          />
        </Card>
      </section>
    </AdminOnly>
  );
}

type WizardFooterProps = Readonly<{
  phone: boolean;
  setupReturn: string | null;
  phase: Phase;
  busy: boolean;
  hasLead: boolean;
  web: boolean;
  hasWebChoice: boolean;
  noLeads: boolean;
  plan: ReturnType<typeof useServerLeadPlan>["data"];
  openSlug: string | null;
  onBack: () => void;
  onAnother: () => void;
}>;

/* The wizard's foot: the way out or back, and the way on. A phone puts them in the shared bottom bar (CL-610.10: Cancel/Back left, Continue/Create right); a desktop draws them in the card's two groups, unchanged. */
function WizardFooter({ phone, setupReturn, phase, busy, hasLead, web, hasWebChoice, noLeads, plan, openSlug, onBack, onAnother }: WizardFooterProps) {
  const { t } = useT();
  const navigate = useNavigate();
  const createBlocked = web ? !plan || plan.problems.length > 0 : !hasLead;
  const cancelVariant = phone ? undefined : "ghost";
  const back = (
    <>
      {phase === 1 ? <Button variant={cancelVariant} to={setupReturn ?? "/settings/projects"}>{t("wizard.cancel")}</Button> : null}
      {phase === 2 || phase === 3 ? <Button icon={<Icon name="arrow-left" size="sm" />} aria-disabled={busy || undefined} onClick={() => { if (!busy) onBack(); }}>{t("wizard.back")}</Button> : null}
    </>
  );
  const forward = (
    <>
      {phase === 1 || phase === 2 ? (
        <Button variant={continueIsPrimary(phase, hasLead || (web && hasWebChoice)) ? "primary" : undefined} type="submit" disabled={phase === 2 && noLeads && !web}>
          {t("wizard.continue")}<Icon name="arrow-right" size="sm" />
        </Button>
      ) : null}
      {phase === 3 ? (
        <Button variant="primary" type="submit" aria-disabled={busy || createBlocked || undefined}>
          {busy ? <><span className="spinner" aria-hidden="true" />{t("wizard.creating")}</> : t("wizard.create")}
        </Button>
      ) : null}
      {phase === "done" && openSlug !== null ? (
        setupReturn ? <>
          <Button to={`/p/${openSlug}`}>{t("wizard.done.open")}</Button>
          <Button variant="primary" to={projectSetupLink(openSlug)}>{t("onboarding.project.back")}</Button>
        </> : <>
          <Button onClick={onAnother}>{t("wizard.done.another")}</Button>
          <Button variant="primary" onClick={() => navigate(`/p/${openSlug}`)}>{t("wizard.done.open")}</Button>
        </>
      ) : null}
    </>
  );
  if (phone) return <FormActions label={t("wizard.title")}>{back}{forward}</FormActions>;
  return (
    <div className="wizard-actions">
      <div>{back}</div>
      <div>{forward}</div>
    </div>
  );
}

/** The server's own sentence for a refused effort (the plan card), else `null`: the general line shows. */
function planSentence(error: unknown): string | null {
  const refusal = error ? startRefusal(error) : null;
  return refusal !== null && "sentence" in refusal ? refusal.sentence : null;
}

function FailureNotice({ failure, keyName, slug, agent, home, onBack }: { failure: CreateFailure; keyName: string; slug: string; agent: string; home: string | null; onBack: (to: Step, focusId: string) => void }) {
  const { t } = useT();
  const text = {
    key: t("wizard.failed.key", { key: keyName }),
    slug: t("wizard.failed.slug", { slug }),
    reserved: t("wizard.failed.reserved", { key: keyName }),
    keyBad: t("wizard.failed.keyBad", { key: keyName }),
    slugBad: t("wizard.failed.slugBad", { slug }),
    root: home ? t("wizard.failed.rootHome", { home }) : t("wizard.failed.root"),
    lead: t("wizard.failed.lead", { agent }),
    projectName: t("wizard.failed.name"),
    startRepo: t("wizard.failed.startRepo"),
    startBranch: t("wizard.failed.startBranch"),
    rate: t("lead.failed.rate"),
    forbidden: t("lead.failed.forbidden"),
    effort: failure.kind === "effort" ? failure.sentence : "",
    fault_nothing_saved: t("error.fault_nothing_saved"),
    fault_maybe_saved: t("error.fault_maybe_saved"),
    disk_full: t("error.disk_full"),
    disk_full_maybe_saved: t("error.disk_full_maybe_saved"),
    other: t("wizard.failed.other"),
  }[failure.kind];
  const back: { to: Step; label: string; focus: string } | null =
    failure.kind === "key" || failure.kind === "reserved" || failure.kind === "keyBad" ? { to: 1, label: "wizard.failed.backKey", focus: "p-key" }
    : failure.kind === "root" ? { to: 1, label: "wizard.failed.backRoot", focus: "p-root" }
    : failure.kind === "slug" || failure.kind === "slugBad" ? { to: 1, label: "wizard.failed.backSlug", focus: "p-slug" }
    : failure.kind === "lead" ? { to: 2, label: "wizard.failed.backLead", focus: "l-ex" }
    : failure.kind === "projectName" ? { to: 1, label: "wizard.failed.backName", focus: "p-name" }
    : failure.kind === "startRepo" ? { to: 1, label: "wizard.failed.backStartRepo", focus: "p-repo" }
    : failure.kind === "startBranch" ? { to: 1, label: "wizard.failed.backStartBranch", focus: "p-branch" }
    : null;
  return (
    <Card variant="notice" state="attention" role="alert">
      <Card.Body>
        <p className="notice-text"><span className="notice-title"><Icon name="alert" size="sm" />{t(maybeSaved(failure.kind) ? "common.error" : "wizard.failed.title")}</span><span className="notice-hint">{text}</span></p>
        {back ? <div className="notice-actions"><Button size="sm" icon={<Icon name="arrow-left" size="sm" />} onClick={() => onBack(back.to, back.focus)}>{t(back.label)}</Button></div> : null}
      </Card.Body>
    </Card>
  );
}
