/* The sentence for a project's effective route (where a delivery to its lead goes): the agent's own session first, the project's
   fallback only when that is empty, else "cannot be forwarded". */
import type { EffectiveRoute } from "../../../api/types";

type Translate = (key: string, vars?: Record<string, string | number>) => string;

export function routeSentence(t: Translate, route: EffectiveRoute): string {
  if (route.source === "agent" && route.session) return t("project.lead.route", { agent: route.agent, session: route.session });
  if (route.source === "project" && route.session) return t("project.lead.routeProject", { agent: route.agent, session: route.session });
  return t("project.lead.routeNone", { agent: route.agent });
}

/** The compact form for the list: `acme (agent)`, `acme-cloud (project)` or `none`. */
export function routeCell(t: Translate, route: EffectiveRoute): string {
  if (!route.session || !route.source) return t("projects.route.none");
  return t(route.source === "agent" ? "projects.route.agent" : "projects.route.project", { session: route.session });
}
