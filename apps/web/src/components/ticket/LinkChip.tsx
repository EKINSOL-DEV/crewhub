/* Minimal link chip: renders {type, ref, title} through the server's link-type registry (GET /api/links/types).
   T4 owns the full links/LinkChip; swap this file's callers for it once T4 is on main. */
import type { LinkTypeOut } from "../../api/types";
import { useT } from "../../i18n";
import { Chip } from "../primitives";
import { safeHref } from "./format";

interface ChipLink {
  type: string;
  ref: string;
  url?: string;
  title: string | null;
  status: string | null;
}

/* "{ref} · {title}": a missing title drops its token and the separator that goes with it. */
export function chipText(template: string, ref: string, title: string | null): string {
  const filled = title ? template : template.replace(/\s*[·\-–—:|]\s*\{title\}/, "").replace("{title}", "");
  return filled.replace("{ref}", ref).replace("{title}", title ?? "").trim();
}

export function TicketLinkChip({ link, types }: { link: ChipLink; types: LinkTypeOut[] | undefined }) {
  const { t } = useT();
  const type = types?.find((x) => x.id === link.type);
  /* The i18n key link.type.<id> wins over the server's fallback label (PLAN §4). */
  const key = `link.type.${link.type}`;
  const label = t(key) !== key ? t(key) : (type?.label ?? link.type);
  const text = chipText(type?.chip ?? "{ref} · {title}", link.ref, link.title);
  const href = safeHref(link.url);
  const common = {
    type: link.type,
    icon: label.charAt(0).toUpperCase(),
    title: (
      <>
        <span className="sr-only">{label}</span>
        {text}
      </>
    ),
    state: link.status ?? undefined,
    hint: `${label}: ${link.ref}`,
  };
  return href ? <Chip.Link {...common} href={href} target="_blank" rel="noopener noreferrer" /> : <Chip.Link {...common} />;
}
