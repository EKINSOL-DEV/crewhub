/* Small pure helpers of the releases UI: names, the feature adapter, the version suggestion. */
import type { ReleaseRef, ReleaseSummary } from "../../api/types";

type Translate = (key: string, vars?: Record<string, string | number>) => string;

/** `v2026.09.29`, else `#3`. */
export const releaseName = (t: Translate, r: Pick<ReleaseRef, "version" | "number">) =>
  r.version ? t("releases.name.version", { version: r.version }) : t("releases.name.number", { number: r.number });

export const releasesPath = (slug: string) => `/p/${slug}/releases`;
export const releasePagePath = (slug: string, id: string) => `/p/${slug}/releases/${id}`;

/** The rows of every page loaded so far. */
export const allReleases = (data: { pages: { releases: ReleaseSummary[] }[] } | undefined): ReleaseSummary[] => data?.pages.flatMap((p) => p.releases) ?? [];

/** The state chip's key: a draft with an open publish request reads "publish requested". */
export function releaseStateKey(r: Pick<ReleaseSummary, "state" | "deletedAt"> & { publishRequest?: unknown }): "deleted" | "published" | "requested" | "draft" {
  if (r.deletedAt) return "deleted";
  if (r.state === "published") return "published";
  return r.publishRequest ? "requested" : "draft";
}

/* -- the releases feature flag (EKI-274 answer 2) -------------------------------------------------
   The server keeps it in the per-project feature store (`GET /api/projects/{slug}/features`). Until that endpoint is
   deployed, a missing endpoint means "on" for crewhub-loops only. The answer's shape is read tolerantly:
   `{features: {releases: true}}`, `{features: {releases: {value: true}}}`, `{features: [{key: "releases", value: true}]}`
   or the same without the `features` wrapper. Anything else is "unknown" (null). */
export const FALLBACK_SLUG = "crewhub-loops";

export function readReleasesFlag(data: unknown): boolean | null {
  const root = data && typeof data === "object" ? (data as Record<string, unknown>) : null;
  const features = root && "features" in root ? root.features : root;
  const flag = (v: unknown): boolean | null => {
    if (typeof v === "boolean") return v;
    if (v && typeof v === "object" && "value" in v) return flag((v as { value: unknown }).value);
    return null;
  };
  if (Array.isArray(features)) {
    const entry = features.find((f) => f && typeof f === "object" && (f as { key?: unknown }).key === "releases");
    return entry ? flag(entry) : null;
  }
  if (features && typeof features === "object" && "releases" in features) return flag((features as Record<string, unknown>).releases);
  return null;
}

export const releasesEnabled = (slug: string, flag: boolean | null): boolean => flag ?? slug === FALLBACK_SLUG;

/* -- version suggestion -------------------------------------------------------------------------- */

/** The `date` scheme's next version: `YYYY.MM.DD` (UTC), then `.2`, `.3` when that day is taken (the server suggests the
    same on the release itself). Other schemes have nothing to suggest before the draft exists. */
export function suggestVersion(scheme: "date" | "semver" | null, taken: readonly (string | null)[], now: Date = new Date()): string | null {
  if (scheme !== "date") return null;
  const day = `${now.getUTCFullYear()}.${String(now.getUTCMonth() + 1).padStart(2, "0")}.${String(now.getUTCDate()).padStart(2, "0")}`;
  const used = new Set(taken.filter((v): v is string => v !== null));
  if (!used.has(day)) return day;
  let n = 2;
  while (used.has(`${day}.${n}`)) n++;
  return `${day}.${n}`;
}

export const utcDay = (now: Date = new Date()) => now.toISOString().slice(0, 10);

/** The short commit id shown next to a tag. */
export const shortSha = (sha: string | null) => (sha ? sha.slice(0, 7) : "");
