/* A ticket key in a text (CL-114): a `chip-link` to the ticket, with its current title and state in a hover card (`KeyCard`) and in its accessible name. It is a link at once (no
   layout change when the lookup answers); a key the lookup says is not there (no such ticket, or not readable) goes back to plain text.
   A failed lookup leaves the link as it is. */
import { createContext, useContext, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { keys as queryKeys } from "../../api/keys";
import { useProjects } from "../../api/projects";
import { loadTicketKey, ticketKeyQuery, useTicketKey } from "../../api/ticketKeys";
import type { ProjectsResponse } from "../../api/types";
import { useT } from "../../i18n";
import { Chip } from "../primitives";
import { KeyCard, useKeyCard } from "./KeyCard";
import { linkify } from "../richtext/href";
import { keysIn, splitKeys } from "../richtext/keys";
import { splitPrs } from "../richtext/prs";

/** The keys of the projects the app lists. A person sees the active projects: a key of an ARCHIVED project is not linked (a known limit of K1:
    the lookup would answer it, but the project list does not name the key). */
export function useProjectKeys(): string[] {
  const projects = useProjects();
  return (projects.data?.projects ?? []).map((p) => p.key);
}

export function TicketKeyLink({ ticketKey }: { ticketKey: string }) {
  const { t } = useT();
  const found = useTicketKey(ticketKey);
  const card = useKeyCard(ticketKey);
  if (found.data === null) return <>{ticketKey}</>;
  const item = found.data;
  const status = item ? t(`status.${item.status}`) : undefined;
  return (
    <>
      {/* the card carries the title and state: a native tooltip beside it would say it twice */}
      <Chip.Link type="ticket" inline to={`/t/${ticketKey}`} linkKey={ticketKey} label={item ? `${ticketKey}, ${item.title}, ${status}` : undefined} testId="ticket-key-link" extra={card.bind} />
      <KeyCard ticketKey={ticketKey} card={card} />
    </>
  );
}

/* CL-969: the tickets a text names, each once, as chips under it: the status, the key and the title. Only what the lookup answers is drawn, so a key without a ticket and one that this reader may
   not see look the same: the typed text, and no chip. */
const CHIPS_MAX = 5; // the other keys stay links in the text
const keysOf = (text: string, projects: string[]) => linkify(text).flatMap((run) => (run.href ? [] : keysIn(run.text, projects))); // not in an address

function TicketKeyChip({ ticketKey }: { ticketKey: string }) {
  const { t } = useT();
  const item = useTicketKey(ticketKey).data;
  if (!item) return null;
  const { title, status, resolution } = item;
  const state = status === "done" && resolution === "rejected" ? t("resolution.rejected") : t(`status.${status}`);
  return <Chip.Link type="ticket" to={`/t/${ticketKey}`} icon={<Chip.Status value={status} resolution={resolution} iconOnly decorative />} linkKey={ticketKey} title={title} state={state} hint={title} label={`${ticketKey}, ${title}, ${state}`} testId="ticket-key-chip" />;
}

const WAIT_MS = 2000;

/** To wait for the tickets of some texts before they are shown: each text is then drawn with its chips at once, and nothing moves later. A key that was asked before costs nothing. No answer, or none in two
    seconds: the texts come without waiting any longer. */
export function useTicketsFirst(): (texts: string[]) => Promise<void> {
  const qc = useQueryClient();
  return async (texts) => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const asked = async () => {
      const { projects } = await qc.ensureQueryData({ queryKey: queryKeys.projects, queryFn: () => api.get<ProjectsResponse>("/api/projects") });
      const keys = new Set(texts.flatMap((text) => keysOf(text, projects.map((p) => p.key))));
      await Promise.all([...keys].map((key) => qc.ensureQueryData({ queryKey: ticketKeyQuery(key), queryFn: () => loadTicketKey(key), retry: false })));
    };
    await Promise.race([asked().catch(() => undefined), new Promise((done) => { timer = setTimeout(done, WAIT_MS); })]);
    clearTimeout(timer);
  };
}

export function TicketKeyChips({ text, className }: { text: string; className?: string }) {
  const projects = useProjectKeys();
  const keys = [...new Set(keysOf(text, projects))].slice(0, CHIPS_MAX);
  return keys.length > 0 ? <div className={className}>{keys.map((key) => <TicketKeyChip key={key} ticketKey={key} />)}</div> : null;
}

/* CL-251: the repository a `#534` / `PR 534` in a text points at: the release-target repo of the PAGE's project (`owner/name`, as the project stores it, validated there),
   never anything read from the text. No provider (a chat has no project), a project without a repo: plain text, never a guess. */
const PrRepoContext = createContext<string | null>(null);

/** Provides the repo of project `slug` (its release target) to the texts below it. */
export function ProjectPrRepo({ slug, children }: { slug: string; children: ReactNode }) {
  const projects = useProjects();
  const repo = projects.data?.projects.find((p) => p.slug === slug)?.releaseRepo ?? null;
  return <PrRepoContext.Provider value={repo}>{children}</PrRepoContext.Provider>;
}

function PlainOrPrs({ text }: { text: string }) {
  const { t } = useT();
  const repo = useContext(PrRepoContext);
  if (!repo) return <span className="key-text">{text}</span>;
  return splitPrs(text).map((run, i) =>
    run.pr ? (
      <Chip.Link key={i} type="github" inline href={`https://github.com/${repo}/pull/${run.pr}`} target="_blank" rel="noopener noreferrer nofollow" linkKey={run.text} label={t("ticket.pr.link", { n: run.pr, repo })} testId="pr-link" />
    ) : (
      <span key={i} className="key-text">{run.text}</span>
    ),
  );
}

/** A text run with its ticket keys as links, and (inside a project page) its pull request references; everything else as it is. */
export function WithTicketKeys({ text }: { text: string }) {
  const keys = useProjectKeys();
  return splitKeys(text, keys).map((run, i) => (run.key ? <TicketKeyLink key={i} ticketKey={run.key} /> : <PlainOrPrs key={i} text={run.text} />));
}
