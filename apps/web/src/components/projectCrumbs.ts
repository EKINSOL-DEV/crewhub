/* CL-610.11: the crumbs of a project's sub-pages (a release, a report, a scheduled task): "Acme Cards / Releases / First release". The project's name comes from the projects list the
   page chrome already reads (the slug stands in until it has loaded); the section is a link back to its list, and the last crumb, the page itself, is plain. */
import { useProjects } from "../api/projects";
import type { Crumb } from "./Crumbs";

export function useProjectPageCrumbs(slug: string, section: { label: string; path: string }, last: string | undefined): Crumb[] {
  const name = useProjects().data?.projects.find((p) => p.slug === slug)?.name;
  return [{ label: name ?? slug, to: `/p/${slug}` }, { label: section.label, to: section.path }, { label: last ?? section.label }];
}
