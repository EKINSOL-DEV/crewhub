import type { IntakeDirectoryOut, IntakeProjectOut, PrincipalOut } from "../api/types";

export const INTAKE_ROUTE = "/p/:slug/intake/:area?/:requestId?";
type Page = IntakeProjectOut["pages"][number];
type Target = { name: Page } | { name: "review"; requestId: string };
type Viewer = Pick<PrincipalOut, "kind" | "id" | "restricted" | "isOwner" | "role">;

/** Never reuse a previous person's links or let a restricted account enter the regular shell. */
export function visibleProjects(viewer: Viewer, data: IntakeDirectoryOut): IntakeProjectOut[] {
  if (viewer.kind !== "user" || viewer.id !== data.personId || Boolean(viewer.restricted) !== data.restricted) return [];
  return data.projects.flatMap((project): IntakeProjectOut[] => {
    if (viewer.restricted) {
      return project.pages.includes("requests") ? [{
        ...project, pages: ["requests"], reviewTargets: [], reviewKeys: {}, waiting: 0, classified: 0, held: 0, secondPersonMissing: false, choose: false, classes: {}, destinations: [], canClassify: false, canDecline: false,
      }] : [];
    }
    const pages = project.pages.filter((page) => {
      if (page === "notices") return viewer.role === "admin" && viewer.isOwner === true;
      if (page === "prompts" || page === "policies") return viewer.role === "admin";
      return page === "requests" || page === "inbox" || page === "visibility";
    });
    return pages.length || project.reviewTargets.length ? [{ ...project, pages }] : [];
  });
}

export function targetFor(project: IntakeProjectOut, area?: string, requestId?: string): Target | null {
  if (!area && !requestId) {
    if (project.pages.length) return { name: project.pages[0] };
    const first = project.reviewTargets[0];
    return first ? { name: "review", requestId: first } : null;
  }
  if (area === "review" && requestId && project.reviewTargets.includes(requestId)) return { name: area, requestId };
  const page = project.pages.find((name) => name === area);
  return page && !requestId ? { name: page } : null;
}

export function intakePath(slug: string, target?: Target) {
  const root = "/p/" + encodeURIComponent(slug) + "/intake";
  if (!target) return root;
  return root + "/" + target.name + (target.name === "review" ? "/" + encodeURIComponent(target.requestId) : "");
}
