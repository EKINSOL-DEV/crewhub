/** Keep the return path in the URL so project settings work in a new tab too.
    Only the project's slug travels, never an arbitrary redirect target. */
export function projectSetupLink(slug?: string | null) {
  return "/onboarding?step=project" + (slug ? `&project=${encodeURIComponent(slug)}` : "");
}

export function fromSetupQuery(slug?: string | null) {
  return "?from=setup" + (slug ? `&project=${encodeURIComponent(slug)}` : "");
}

export function editSetupProject(slug: string) {
  return `/settings/projects/${encodeURIComponent(slug)}${fromSetupQuery(slug)}`;
}
