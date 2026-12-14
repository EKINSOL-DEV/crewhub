/* How a release is named in the archive: a published release by its version (or #number), a draft as "Draft #number". */
import type { ReleaseRef } from "../../api/types";

type Translate = (key: string, vars?: Record<string, string | number>) => string;

export function releaseShort(t: Translate, r: ReleaseRef): string {
  if (r.state === "draft") return t("archive.release.short.draft", { number: r.number });
  return r.version ? t("archive.release.short.published", { version: `v${r.version}` }) : t("archive.release.short.publishedNoVersion", { number: r.number });
}

export function releaseLong(t: Translate, r: ReleaseRef): string {
  if (r.state === "draft") return t("archive.release.draft", { number: r.number });
  return r.version ? t("archive.release.published", { version: `v${r.version}` }) : t("archive.release.publishedNoVersion", { number: r.number });
}

/* The release page of a ticket's release (stubs until the Releases tab ships). */
