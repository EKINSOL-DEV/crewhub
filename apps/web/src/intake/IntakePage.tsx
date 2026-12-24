import { Navigate, useLocation, useMatch, type NavigateFunction } from "react-router-dom";
import { useState, type ReactNode } from "react";
import { intakeClient } from "../api/intake";
import type { IntakeProjectOut } from "../api/types";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { Button, Field } from "../components/primitives";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { ProjectBarOnly } from "../mobile/ProjectBarOnly";
import NotFoundPage from "../pages/NotFound";
import { IntakeAccess, useDirectory } from "./Directory";
import { Intake } from "./Intake";
import { INTAKE_ROUTE, intakePath, targetFor } from "./navigation";

export function IntakeLinks({ project, area, requestId }: { project: IntakeProjectOut; area?: string; requestId?: string }) {
  const { t } = useT();
  const current = targetFor(project, area, requestId);
  return <nav className="cluster" aria-label={t("intake.sections")}>
    {project.pages.map((name) => <Button key={name} size="sm" to={intakePath(project.slug, { name })}
      variant={current?.name === name ? "primary" : "default"} aria-current={current?.name === name ? "page" : undefined}>
      {t("intake." + name)}
    </Button>)}
    {project.reviewTargets.map((id, i) => {
      const active = current?.name === "review" && current.requestId === id;
      return <Button key={id} size="sm" to={intakePath(project.slug, { name: "review", requestId: id })}
        variant={active ? "primary" : "default"} aria-current={active ? "page" : undefined}>
        {t("intake.reviewNumber", { key: project.reviewKeys[id] ?? String(i + 1) })}
      </Button>;
    })}
  </nav>;
}

type Said = { requestId: string; text: string; at: string };

function ProjectIntake({ project, personal = false, said, onSaid }: { project: IntakeProjectOut; personal?: boolean; said?: Said | null; onSaid?: (requestId: string, text: string) => void }) {
  const { t } = useT();
  const directory = useDirectory();
  const { area, requestId } = useMatch(INTAKE_ROUTE)?.params ?? {};
  const current = personal ? targetFor(project, "requests") : targetFor(project, area, requestId);
  if (!current || !directory) return <section className="stack intake-page">
    {!personal && <IntakeLinks project={project} area={area} requestId={requestId} />}
    <p role="status">{t(said?.text ?? (area === "review" ? "intake.review.gone" : "intake.unavailable"))}</p>
  </section>;
  const api = intakeClient(project.projectId, directory.send);
  return <IntakeAccess.Provider value={project}>
    <section className="stack intake-page" aria-label={t("board.tab.intake")}>
      {!personal && <IntakeLinks project={project} area={area} requestId={requestId} />}
      {project.choose && !personal && current.name !== "visibility" && <div className="cluster" role="status">
        <p>{t("intake.choose.waits")}{!project.pages.includes("visibility") && <> {t("intake.choose.who")}</>}</p>
        {project.pages.includes("visibility") && <Button size="sm" to={intakePath(project.slug, { name: "visibility" })}>{t("intake.choose.open")}</Button>}
      </div>}
      {said && !(current.name === "review" && current.requestId === said.requestId) && <p role="status">{t(said.text)}</p>}
      <Intake personId={directory.personId} api={api} page={current} onAnswered={(text) => { if (current.name === "review") onSaid?.(current.requestId, text); }} />
    </section>
  </IntakeAccess.Provider>;
}

export function IntakePage() {
  const { t } = useT();
  const phone = usePageLayout();
  const directory = useDirectory();
  const { slug, area } = useMatch(INTAKE_ROUTE)?.params ?? {};
  // An answered review leaves the directory, and a project may leave with it: what was said stays until the person goes elsewhere
  const { key } = useLocation();
  const [answer, setAnswer] = useState<Said | null>(null);
  const said = answer?.at === key ? answer : null;
  if (!directory) return <NotFoundPage />;
  const project = directory.projects.find((row) => row.slug === slug);
  if (!project) return <main className="page">
    <p role="status">{t(said ? said.text : directory.loading ? "common.loading" : area === "review" && directory.loaded ? "intake.review.gone" : "intake.unavailable")}</p>
  </main>;
  return <main><div className="page">
    {phone ? <ProjectBarOnly current="intake" slug={project.slug} /> : <ProjectTabs current="intake" slug={project.slug} search="" />}
    <ProjectIntake project={project} said={said} onSaid={(requestId, text) => setAnswer({ requestId, text, at: key })} />
  </div></main>;
}

/** Never render an outlet, regular project list, sidebar or live stream here. */
export function RestrictedRequests({ fallback, navigate, signOut }: {
  fallback: ReactNode; navigate: NavigateFunction; signOut: () => void;
}) {
  const { t } = useT();
  const directory = useDirectory();
  const projectLink = useMatch("/p/*");
  const target = useMatch(INTAKE_ROUTE)?.params;
  const projects = directory?.projects.filter((project) => project.pages.includes("requests")) ?? [];
  if (!projects.length) return fallback;
  // Only an ordinary entry may choose the first project. A broken or unsupported
  // project link requires an explicit choice, even when just one project remains.
  if (!projectLink) return <Navigate replace to={intakePath(projects[0].slug, { name: "requests" })} />;
  const project = target && !target.requestId && (!target.area || target.area === "requests")
    ? projects.find((row) => row.slug === target.slug)
    : undefined;
  return <main className="stack intake-page intake-personal">
    <div className="cluster intake-rule">
      <Field control="select" label={t("intake.project")} value={project?.slug ?? ""}
        onChange={(event) => void navigate(intakePath(event.target.value, { name: "requests" }))}>
        {!project && <option value="" disabled>{t("intake.chooseProject")}</option>}
        {projects.map((row) => <option key={row.projectId} value={row.slug}>{row.name}</option>)}
      </Field>
      <Button onClick={signOut}>{t("shell.restricted.signOut")}</Button>
    </div>
    {project ? <ProjectIntake project={project} personal /> : <p role="status">{t("intake.unavailable")}</p>}
  </main>;
}
