import { Link } from "react-router-dom";
import { useT } from "../i18n";
import { customChips } from "./custom";
import { LinkIcon } from "./LinkIcon";
import type { LinkChipProps } from "./props";
import { formatChip } from "./registry";

// kit.css tints chips by `data-link`; the design calls the pull-request chip `github`.
const DATA_LINK: Record<string, string> = { github_pr: "github" };

function isSafeHref(url: string | undefined): url is string {
  if (!url) return false;
  // `//host` is protocol-relative, so only a single leading slash is an in-app path.
  return /^https?:\/\//i.test(url) || /^\/(?!\/)/.test(url);
}

function displayKey(typeId: string, ref: string): string {
  if (typeId !== "url") return ref;
  try {
    return new URL(ref).hostname.replace(/^www\./, "");
  } catch {
    return ref;
  }
}

/** One link: icon, key, title, state. Without a title (no key configured, or a failed fetch) it is icon + ref. */
export function LinkChip(props: LinkChipProps) {
  const { t } = useT();
  const Custom = customChips[props.link.type];
  if (Custom) return <Custom {...props} />;
  const { link, types } = props;
  const type = types?.find((x) => x.id === link.type);
  const key = displayKey(link.type, link.ref);
  const hint = formatChip(type?.chip ?? "{ref}", key, link.title);
  // Tickets carry the ticket status (enums.ts), the others the remote state (open/merged/closed or free text).
  const prefix = link.type === "ticket" ? "status" : "link.status";
  const label = link.status ? t(`${prefix}.${link.status}`) : "";
  const state = link.status && label === `${prefix}.${link.status}` ? link.status : label;
  const body = (
    <>
      <span className="link-type">
        <LinkIcon name={type?.icon ?? "link"} />
        <span className="sr-only">{t(`link.type.${link.type}`)}</span>
      </span>
      <span className="link-key">{key}</span>
      {link.title ? <span className="link-title">{link.title}</span> : null}
      {state ? <span className="link-state">{state}</span> : null}
    </>
  );
  const common = {
    className: "chip chip-link",
    "data-link": DATA_LINK[link.type] ?? link.type,
    "data-fetch-error": link.fetchError ? "true" : undefined,
    title: link.fetchError && !link.title ? `${hint} · ${t("link.titleUnavailable")}` : hint,
  };
  if (!isSafeHref(link.url)) return <span {...common}>{body}</span>;
  if (link.url.startsWith("/")) {
    return (
      <Link {...common} to={link.url}>
        {body}
      </Link>
    );
  }
  return (
    <a {...common} href={link.url} target="_blank" rel="noopener noreferrer">
      {body}
    </a>
  );
}
