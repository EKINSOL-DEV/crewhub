/* The Git plugin's tab (CL-501 S4): the sub-menu and the Overview (the latest commits, pull requests and issues of the project's GitHub repository), read from what the
   server kept (the background cycle fills it; opening the tab never asks GitHub). Everything it imports comes from the SDK; every word is in ../i18n/en.json.
   What comes from GitHub (titles, names, branches, labels, commit messages) came from strangers: it is shown as TEXT, never as markup, and the one link per row comes from its
   `url` field only (a checked https://github.com/... address), in a new tab with rel noopener. The SDK has no text, heading, list or tab primitive: the sub-menu is the kit's
   own `segmented-scroll` row of `btn-segmented` Buttons (the same pieces Settings uses on a phone), the rest plain p, strong and ul with the kit's `stack`, `cluster`, `muted`, `mono`. */
import {
  Button,
  Card,
  Chip,
  useEffect,
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
  useState,
  type PluginSdk,
  type PluginWeb,
  type ProjectTabProps,
  type TicketCardProps,
} from "@crewhub/plugin-sdk";

interface Commit { sha: string; message?: string; author?: string; date?: string; url?: string }
interface PullRequest { id: number; title?: string; author?: string; source?: string; target?: string; created?: string; updated?: string; draft?: boolean; state?: string; url?: string }
interface Issue { id: number; title?: string; author?: string; created?: string; updated?: string; labels?: string[]; url?: string }
interface Kind<T> { items: T[] | null; keptAt: string | null; lastWord: string | null; lastWordAt: string | null; taskOpen: boolean }
/* What every route says about the project, besides its list. */
interface Head {
  repo: { owner: string; name: string; branch: string } | null;
  problem: "no_repo" | "no_machine" | "no_person" | null;
  rateLimitedUntil: string | null;
  canRefresh: boolean;
}
interface Overview extends Head {
  commits: Kind<Commit>;
  pullRequests: Kind<PullRequest>;
  issues: Kind<Issue>;
}
type Paged<T> = Head & Kind<T>;
interface Refresh { run: () => void; busy: boolean }

const PAGE_ROWS = 30; // a full page of commits: there may be an older one
const MAX_HISTORY_PAGES = 20;

const PAGES = ["overview", "commits", "prs", "issues"] as const;
type Page = (typeof PAGES)[number];
const REFRESH_COOLDOWN_MS = 60_000;

/* The clock tick that keeps the ages fresh; the words are the app's (`sdk.time`). */
function useNow() {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, []);
  return now;
}
/* A link to GitHub: a Chip.Link in a new tab, only ever from an address that came in a checked field. */
const GitHubLink = ({ href, linkKey, label }: { href: string; linkKey: string; label: string }) => (
  <Chip.Link type="github" href={href} target="_blank" rel="noopener noreferrer" linkKey={linkKey} label={label} />
);

/* One Card: its title, when it was fetched (on this computer), the one-word state of the last try when it was not a success, then the kept rows (or the plain sentence that says why
   there are none). A failed try never takes the last good rows away: they stay, with their age. `footer` is whatever follows the rows (the history's "Older"). */
function KindBody<T>({ sdk, kind, problem, title, titleId, empty, now, row, footer }: { sdk: PluginSdk; kind: Kind<T>; problem: Head["problem"]; title: string; titleId: string; empty: string; now: number; row: (item: T) => React.ReactNode; footer?: React.ReactNode }) {
  const word = kind.lastWord;
  const failed = word !== null && word !== "ok";
  return (
    <Card as="section" aria-labelledby={titleId} data-testid={`git-card-${titleId}`}>
      <Card.Header title={title} titleId={titleId} headingLevel={3} action={failed ? <Chip tone="warn">{sdk.t(`word.${word}`)}</Chip> : undefined} />
      <Card.Body className="stack">
        {kind.keptAt ? <p className="muted">{sdk.t("fetched", { age: sdk.time.ago(kind.keptAt, now) })}</p> : null}
        {failed && SAY.has(word) ? <p role="status">{sdk.t(`say.${word}`)}</p> : null}
        {failed && !SAY.has(word) ? <p role="status">{sdk.t("say.failed")}</p> : null}
        {failed && kind.items !== null && kind.keptAt ? <p className="muted">{sdk.t("stale", { age: sdk.time.ago(kind.keptAt, now) })}</p> : null}
        {kind.items === null ? (
          <p className="muted">{kind.taskOpen ? sdk.t("waiting") : failed ? null : sdk.t(problem === "no_machine" ? "first.no_machine" : "first")}</p>
        ) : kind.items.length === 0 ? (
          <p className="muted">{empty}</p>
        ) : (
          <ul className="list stack">{kind.items.map((item, i) => <li key={i}>{row(item)}</li>)}</ul>
        )}
        {footer}
      </Card.Body>
    </Card>
  );
}
const SAY = new Set(["no_gh", "not_signed_in", "failed", "timeout", "too_big", "expired"]);

const meta = (parts: (string | null | undefined | false)[]) => parts.filter(Boolean).join(" · ");

/* One row: the link (or key) chip, then ONE column that holds the title (with its extra chips) and the "author · time" line under it, so a title that wraps keeps the line
   under the title's own left edge, never back under the chip. The column may shrink (min-width 0) so a long title wraps inside it. The kit's `--gap` is the stack's own gap. */
function Row({ lead, title, extra, meta: line }: { lead: React.ReactNode; title: string; extra?: React.ReactNode; meta: string }) {
  return (
    <div className="cluster" style={{ flexWrap: "nowrap", alignItems: "flex-start" }}>
      {lead}
      <div className="stack" style={{ minWidth: 0, ["--gap" as string]: "var(--space-1)" }}>
        <div className="cluster">
          <strong>{title}</strong>
          {extra}
        </div>
        <span className="muted">{line}</span>
      </div>
    </div>
  );
}

/* The three kinds of row, shared by the Overview and the pages. */
const commitRow = (sdk: PluginSdk, now: number) => (c: Commit) => (
  <Row
    lead={c.url ? <GitHubLink href={c.url} linkKey={c.sha.slice(0, 7)} label={sdk.t("commits.open", { sha: c.sha.slice(0, 7) })} /> : <span className="mono">{c.sha.slice(0, 7)}</span>}
    title={c.message ?? ""}
    meta={meta([c.author, c.date ? sdk.time.ago(c.date, now) : null])}
  />
);
const prRow = (sdk: PluginSdk, now: number) => (p: PullRequest) => (
  <Row
    lead={p.url ? <GitHubLink href={p.url} linkKey={`#${p.id}`} label={sdk.t("prs.open", { n: p.id })} /> : <span className="mono">#{p.id}</span>}
    title={p.title ?? ""}
    extra={p.draft ? <Chip>{sdk.t("prs.draft")}</Chip> : p.state === "closed" ? <Chip>{sdk.t("prs.closed")}</Chip> : null}
    meta={meta([p.author, p.source && p.target ? `${p.source} → ${p.target}` : (p.source ?? p.target), p.updated || p.created ? sdk.time.ago(p.updated ?? p.created, now) : null])}
  />
);
const issueRow = (sdk: PluginSdk, now: number) => (i: Issue) => (
  <Row
    lead={i.url ? <GitHubLink href={i.url} linkKey={`#${i.id}`} label={sdk.t("issues.open", { n: i.id })} /> : <span className="mono">#{i.id}</span>}
    title={i.title ?? ""}
    extra={(i.labels ?? []).map((l) => <Chip key={l}>{l}</Chip>)}
    meta={meta([i.author, i.updated || i.created ? sdk.time.ago(i.updated ?? i.created, now) : null])}
  />
);

/* The line above every page: the repository, Refresh (an admin's; a member is told the tab updates itself), the plain sentence when nothing can be fetched, and GitHub's limit. */
function Toolbar({ sdk, head, refresh, cooling }: { sdk: PluginSdk; head: Head; refresh: Refresh; cooling: boolean }) {
  return (
    <>
      <div className="cluster">
        {head.repo ? <span className="mono muted">{sdk.t("repo", { owner: head.repo.owner, name: head.repo.name, branch: head.repo.branch })}</span> : null}
        {head.canRefresh ? (
          <Button size="sm" onClick={refresh.run} disabled={refresh.busy || cooling || head.problem !== null}>{sdk.t("refresh")}</Button>
        ) : (
          <span className="muted">{sdk.t("refresh.admin")}</span>
        )}
      </div>
      {head.problem ? <p role="status" data-testid="git-problem">{sdk.t(`problem.${head.problem}`)}</p> : null}
      {head.rateLimitedUntil ? <p role="status">{sdk.t("rateLimited", { time: sdk.time.future(head.rateLimitedUntil) })}</p> : null}
    </>
  );
}

/* A task that is open lands within a watch pass (10 s): look often then, else once in a while. */
const pollWhen = (open: boolean | undefined) => (open ? 4_000 : 60_000);

function OverviewPage({ sdk, slug, refresh, cooling }: ProjectTabProps & { refresh: Refresh; cooling: boolean }) {
  const now = useNow();
  const query = useQuery({
    queryKey: ["plugin", sdk.id, "overview", slug],
    queryFn: () => sdk.api.get<Overview>(`/projects/${slug}/overview`),
    refetchInterval: (q) => {
      const d = q.state.data;
      return pollWhen(d && (d.commits.taskOpen || d.pullRequests.taskOpen || d.issues.taskOpen));
    },
  });
  const data = query.data;
  if (!data) return <p className="muted" role="status">{sdk.t("loading")}</p>;
  return (
    <div className="stack" data-testid="git-overview">
      <Toolbar sdk={sdk} head={data} refresh={refresh} cooling={cooling} />
      <div className="stack">
        <KindBody sdk={sdk} kind={data.commits} problem={data.problem} now={now} title={sdk.t("commits.title")} titleId="git-commits" empty={sdk.t("commits.empty")} row={commitRow(sdk, now)} />
        <KindBody sdk={sdk} kind={data.pullRequests} problem={data.problem} now={now} title={sdk.t("prs.title")} titleId="git-prs" empty={sdk.t("prs.empty")} row={prRow(sdk, now)} />
        <KindBody sdk={sdk} kind={data.issues} problem={data.problem} now={now} title={sdk.t("issues.title")} titleId="git-issues" empty={sdk.t("issues.empty")} row={issueRow(sdk, now)} />
      </div>
    </div>
  );
}

/* Pull requests and Issues: the whole kept list (30), each row with its link out to GitHub. */
function ListPage<T>({ sdk, slug, path, title, titleId, empty, row, refresh, cooling }: ProjectTabProps & { path: string; title: string; titleId: string; empty: string; row: (sdk: PluginSdk, now: number) => (item: T) => React.ReactNode; refresh: Refresh; cooling: boolean }) {
  const now = useNow();
  const query = useQuery({
    queryKey: ["plugin", sdk.id, path, slug],
    queryFn: () => sdk.api.get<Paged<T>>(`/projects/${slug}/${path}`),
    refetchInterval: (q) => pollWhen(q.state.data?.taskOpen),
  });
  const data = query.data;
  if (!data) return <p className="muted" role="status">{sdk.t("loading")}</p>;
  return (
    <div className="stack" data-testid={`git-${path}`}>
      <Toolbar sdk={sdk} head={data} refresh={refresh} cooling={cooling} />
      <KindBody sdk={sdk} kind={data} problem={data.problem} now={now} title={title} titleId={titleId} empty={empty} row={row(sdk, now)} />
    </div>
  );
}

/* Commit history: page 1 is what the cycle keeps; "Older" asks for the next page of 30, ON DEMAND (the server asks the computer for that one page; it lands within a watch
   pass, so the page is polled while its task is open). A page the server could not ask for (the computer is busy, GitHub's limit, no reading yet) says so and can be
   tried again. Pages are joined and a commit that moved onto an older page in the meantime is shown once. */
function HistoryPage({ sdk, slug, refresh, cooling }: ProjectTabProps & { refresh: Refresh; cooling: boolean }) {
  const now = useNow();
  const [count, setCount] = useState(1);
  const results = useQueries({
    queries: Array.from({ length: count }, (_, i) => ({
      queryKey: ["plugin", sdk.id, "commits", slug, i + 1],
      queryFn: () => sdk.api.get<Paged<Commit> & { page: number }>(`/projects/${slug}/commits?page=${i + 1}`),
      refetchInterval: (q: { state: { data?: Paged<Commit> } }) => pollWhen(q.state.data?.taskOpen),
    })),
  });
  const first = results[0]?.data;
  const last = results[count - 1];
  if (!first) return <p className="muted" role="status">{sdk.t("loading")}</p>;
  const seen = new Set<string>();
  const items: Commit[] = [];
  for (const r of results) for (const c of r.data?.items ?? []) if (!seen.has(c.sha)) { seen.add(c.sha); items.push(c); }
  const lastData = last?.data;
  const waiting = count > 1 && lastData !== undefined && lastData.items === null && lastData.taskOpen;
  const unavailable = count > 1 && lastData !== undefined && lastData.items === null && !lastData.taskOpen && lastData.lastWord === null;
  const more = lastData?.items != null && lastData.items.length >= PAGE_ROWS && count < MAX_HISTORY_PAGES;
  const footer = (
    <>
      {waiting ? <p className="muted" role="status">{sdk.t("commits.waiting")}</p> : null}
      {unavailable ? (
        <p role="status">
          {sdk.t("commits.unavailable")} <Button size="sm" onClick={() => void last?.refetch()}>{sdk.t("retry")}</Button>
        </p>
      ) : null}
      {more && !first.problem ? <div><Button onClick={() => setCount(count + 1)}>{sdk.t("commits.older")}</Button></div> : null}
    </>
  );
  return (
    <div className="stack" data-testid="git-history">
      <Toolbar sdk={sdk} head={first} refresh={refresh} cooling={cooling} />
      <KindBody sdk={sdk} kind={{ ...first, items: first.items === null ? null : items }} problem={first.problem} now={now} title={sdk.t("history.title")} titleId="git-history-title" empty={sdk.t("commits.empty")} row={commitRow(sdk, now)} footer={footer} />
    </div>
  );
}

function GitTab({ sdk, slug }: ProjectTabProps) {
  const qc = useQueryClient();
  const now = useNow();
  const [page, setPage] = useState<Page>("overview");
  const [coolUntil, setCoolUntil] = useState(0);
  const post = useMutation({
    mutationFn: () => sdk.api.post(`/projects/${slug}/refresh`),
    onSuccess: () => {
      setCoolUntil(Date.now() + REFRESH_COOLDOWN_MS);
      void qc.invalidateQueries({ queryKey: ["plugin", sdk.id] }); // every page reads again, whichever is open
    },
  });
  const refresh: Refresh = { run: () => post.mutate(), busy: post.isPending };
  const cooling = now < coolUntil;
  const shared = { sdk, slug, refresh, cooling };
  return (
    <div className="stack" data-testid="git-tab">
      <div className="segmented-scroll" role="group" aria-label={sdk.t("nav")} data-testid="git-nav">
        {PAGES.map((p) => (
          <Button key={p} variant="segmented" pressed={page === p} onClick={() => setPage(p)}>{sdk.t(`nav.${p}`)}</Button>
        ))}
      </div>
      {page === "overview" ? <OverviewPage {...shared} /> : null}
      {page === "commits" ? <HistoryPage {...shared} /> : null}
      {page === "prs" ? <ListPage<PullRequest> {...shared} path="pull-requests" title={sdk.t("prs.page")} titleId="git-prs-page" empty={sdk.t("prs.empty")} row={prRow} /> : null}
      {page === "issues" ? <ListPage<Issue> {...shared} path="issues" title={sdk.t("issues.page")} titleId="git-issues-page" empty={sdk.t("issues.empty")} row={issueRow} /> : null}
    </div>
  );
}

/* CL-521: the ticket's Git card (the side column). Made on the server from what the Git tab ALREADY KEPT: the open pull requests and the commits whose title, branch or first line name
   the ticket's key as a whole word (CL-497, never CL-4970). Opening a ticket asks nothing of GitHub. "Search older" is a person's click: it asks the computer's gh to search the repository's whole
   history for the key (the server rate-limits it: once per ticket per minute); what it finds that the kept pages did not have is listed under "Found by searching GitHub". An empty card is small.
   Same rows, same links, same text-only rule as the tab. */
interface SearchState { state: "idle" | "open" | "done" | "failed"; word: string | null; keptAt: string | null; nextAt: string | null }
interface TicketGit extends Head {
  key: string;
  pullRequests: PullRequest[];
  commits: Commit[];
  more: { commits: boolean; prs: boolean };
  searched: { commits: number; prs: number; oldest: string | null };
  keptAt: string | null;
  search: SearchState;
  foundCommits: Commit[];
  foundPullRequests: PullRequest[];
}

function GitCard({ sdk, slug, ticketRef }: TicketCardProps) {
  const now = useNow();
  const qc = useQueryClient();
  const queryKey = ["plugin", sdk.id, "ticket", slug, ticketRef];
  const query = useQuery({
    queryKey,
    queryFn: () => sdk.api.get<TicketGit>(`/projects/${slug}/tickets/${ticketRef}/git`),
    refetchInterval: (q) => pollWhen(q.state.data?.search.state === "open"),
  });
  const ask = useMutation({
    mutationFn: () => sdk.api.post(`/projects/${slug}/tickets/${ticketRef}/git/search`),
    onSettled: () => void qc.invalidateQueries({ queryKey }),
  });
  const data = query.data;
  if (!data) return null; // loading, or the server said no (not a member): no card rather than a broken one
  const search = data.search;
  const shown = data.pullRequests.length + data.commits.length + data.foundPullRequests.length + data.foundCommits.length;
  const cooling = search.nextAt !== null && Date.parse(search.nextAt) > now;
  const canAsk = data.problem === null && search.state !== "open" && !cooling && !ask.isPending;
  const failedWord = search.state === "failed" && search.word ? search.word : null;
  const error = ask.error as { status?: number } | null;
  return (
    <Card as="section" aria-labelledby="git-ticket-title" data-testid="git-ticket-card">
      <Card.Header title={sdk.t("card.title")} titleId="git-ticket-title" headingLevel={3} />
      <Card.Body className="stack">
        {data.problem && shown === 0 ? <p className="muted" role="status">{sdk.t(`problem.${data.problem}`)}</p> : null}
        {shown === 0 ? <p>{sdk.t("card.empty", { key: data.key })}</p> : null}
        {data.pullRequests.length > 0 ? (
          <div className="stack">
            <span className="label">{sdk.t("card.prs")}</span>
            <ul className="list stack">{data.pullRequests.map((p) => <li key={p.id}>{prRow(sdk, now)(p)}</li>)}</ul>
          </div>
        ) : null}
        {data.commits.length > 0 ? (
          <div className="stack">
            <span className="label">{sdk.t("card.commits")}</span>
            <ul className="list stack">{data.commits.map((c) => <li key={c.sha}>{commitRow(sdk, now)(c)}</li>)}</ul>
          </div>
        ) : null}
        {data.more.prs || data.more.commits ? <p className="muted">{sdk.t("card.more", { key: data.key })}</p> : null}
        {data.foundPullRequests.length + data.foundCommits.length > 0 ? (
          <div className="stack" data-testid="git-found">
            <span className="label">{sdk.t("card.found")}</span>
            <ul className="list stack">
              {data.foundPullRequests.map((p) => <li key={`pr-${p.id}`}>{prRow(sdk, now)(p)}</li>)}
              {data.foundCommits.map((c) => <li key={c.sha}>{commitRow(sdk, now)(c)}</li>)}
            </ul>
          </div>
        ) : null}
        <p className="muted">
          {data.keptAt ? sdk.t("card.searched", { commits: data.searched.commits, prs: data.searched.prs, age: sdk.time.ago(data.keptAt, now) }) : sdk.t("card.searchedNone")}
        </p>
        {search.state === "open" ? <p className="muted" role="status">{sdk.t("card.searching")}</p> : null}
        {search.keptAt ? <p className="muted">{sdk.t("card.searchedAt", { age: sdk.time.ago(search.keptAt, now) })}</p> : null}
        {search.state === "done" && data.foundPullRequests.length + data.foundCommits.length === 0 ? <p className="muted">{sdk.t("card.searchNone")}</p> : null}
        {failedWord ? <p role="status">{sdk.t(SAY.has(failedWord) ? `say.${failedWord}` : "say.failed")}</p> : null}
        {error ? <p role="alert">{error.status === 429 ? sdk.t("card.search.wait") : error.status === 409 ? sdk.t("card.search.busy") : sdk.t("card.search.error")}</p> : null}
        {data.problem === null && search.state !== "open" ? (
          <div className="stack">
            <div><Button size="sm" onClick={() => ask.mutate()} disabled={!canAsk}>{sdk.t("card.search")}</Button></div>
            <p className="muted">{sdk.t("card.search.hint", { key: data.key })}</p>
          </div>
        ) : null}
      </Card.Body>
    </Card>
  );
}

const git: PluginWeb = {
  projectTabs: [{ id: "git", label: "tab", icon: "route", Component: GitTab }],
  ticketCards: [{ id: "git", place: "side", Component: GitCard }],
};
export default git;
