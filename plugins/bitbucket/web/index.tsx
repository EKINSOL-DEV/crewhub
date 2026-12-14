/* The Bitbucket plugin's tab (CL-259 step 5, piece C): the open pull requests of the project's repository, read on this computer by twg, and the settings of this plugin.
   Everything it imports comes from the SDK; every word is in ../i18n/en.json. What comes from Bitbucket (titles, names, branches) is shown as TEXT, never as markup,
   and the one link per pull request comes from its `url` field only, in a new tab. The SDK has no text, heading or list primitive: plain p, strong, ul with the kit's own
   classes (`stack`, `cluster`, `muted`, `mono`), as the Hello plugin does. */
import {
  Button,
  Card,
  Chip,
  Field,
  useEffect,
  useMutation,
  useQuery,
  useQueryClient,
  useState,
  type PluginSdk,
  type PluginWeb,
  type ProjectTabProps,
} from "@crewhub/plugin-sdk";

const TWG_URL = "https://teamworkgraph.com/";
const NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,61}$/;

interface PullRequest {
  id: number;
  title?: string;
  author?: string;
  source?: string;
  target?: string;
  created?: string;
  updated?: string;
  state?: string;
  url?: string;
}
interface Answer {
  coupled: boolean;
  thisComputer: { twgInstalled: boolean | null } | null; // null: crewhub cannot ask this computer
  pullRequests: PullRequest[] | null;
  keptAt: string | null;
  lastWord: string | null;
  lastWordAt: string | null;
  taskOpen: boolean;
  busy: boolean;
}
interface ThisComputer {
  thisComputer: { twgInstalled: boolean | null } | null;
  canChange: boolean; // an admin
}

/* The clock tick that keeps the ages fresh; the words are the app's (`sdk.time`). */
function useNow() {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, []);
  return now;
}
/* A link to another site: a Chip.Link in a new tab, with rel noopener, only ever from an address that came in a checked field. */
const ExternalLink = ({ href, label, aria }: { href: string; label: string; aria?: string }) => (
  <Chip.Link type="bitbucket" href={href} target="_blank" rel="noopener noreferrer" title={label} label={aria ?? label} />
);

/* One plain sentence for the state of the tab; the list below it is whatever was kept. */
function Notes({ sdk, data, now }: { sdk: PluginSdk; data: Answer; now: number }) {
  const word = data.lastWord;
  const notes: { key: string; text: string; link?: boolean }[] = [];
  if (data.thisComputer === null) notes.push({ key: "no_machine", text: sdk.t("note.no_machine") });
  else if (!data.coupled) notes.push({ key: "not_coupled", text: sdk.t("note.not_coupled") });
  else if (data.thisComputer.twgInstalled === false) notes.push({ key: "twg_missing", text: sdk.t("note.twg_missing"), link: true });
  else {
    if (data.thisComputer.twgInstalled === null) notes.push({ key: "twg_unknown", text: sdk.t("note.twg_unknown") });
    if (data.taskOpen) notes.push({ key: "waiting", text: sdk.t("note.waiting") });
    else if (data.busy) notes.push({ key: "busy", text: sdk.t("note.busy") });
    else if (word === "no_twg") notes.push({ key: "no_twg", text: sdk.t("note.no_twg"), link: true });
    else if (word === "not_signed_in") notes.push({ key: "not_signed_in", text: sdk.t("note.not_signed_in") });
    else if (word === "failed") notes.push({ key: "failed", text: sdk.t("note.failed") });
    else if (word === "timeout") notes.push({ key: "timeout", text: sdk.t("note.timeout") });
    else if (word === "too_big") notes.push({ key: "too_big", text: sdk.t("note.too_big") });
    else if (word === "expired") notes.push({ key: "expired", text: sdk.t("note.expired") });
    else if (word === "bad_values" || word === "unknown_task") notes.push({ key: "differ", text: sdk.t("note.differ") });
    else if (word === "ok" && data.pullRequests !== null && data.pullRequests.length === 0) notes.push({ key: "none", text: sdk.t("note.none") });
  }
  return (
    <>
      {notes.map((n) => (
        <p key={n.key} role="status" data-testid={`bb-note-${n.key}`}>
          {n.text}
          {n.link ? <> <ExternalLink href={TWG_URL} label={sdk.t("note.twg_get")} /></> : null}
        </p>
      ))}
      {data.pullRequests !== null && data.pullRequests.length > 0 && data.keptAt && (word !== "ok" || data.taskOpen) ? (
        <p className="muted" data-testid="bb-note-old">{sdk.t("note.old", { age: sdk.time.ago(data.keptAt, now) })}</p>
      ) : null}
    </>
  );
}

function PullRequests({ sdk, slug }: ProjectTabProps) {
  const qc = useQueryClient();
  const now = useNow();
  const key = ["plugin", sdk.id, "prs", slug];
  const answer = useQuery({
    queryKey: key,
    queryFn: () => sdk.api.get<Answer>(`/projects/${slug}/pull-requests`),
    refetchInterval: (query) => (query.state.data?.taskOpen ? 4000 : false),
  });
  const refresh = useMutation({
    mutationFn: () => sdk.api.post<Answer>(`/projects/${slug}/refresh`),
    onSuccess: (fresh) => qc.setQueryData(key, fresh),
  });
  const data = answer.data;
  return (
    <div className="stack">
      <Card as="section" aria-labelledby="bb-title" data-testid="bb-tab">
        <Card.Header
          title={sdk.t("title")}
          titleId="bb-title"
          action={
            <Button size="sm" onClick={() => refresh.mutate()} disabled={refresh.isPending || !data || data.taskOpen || data.thisComputer === null || !data.coupled}>
              {sdk.t("refresh")}
            </Button>
          }
        />
        <Card.Body className="stack">
          {data ? <Notes sdk={sdk} data={data} now={now} /> : null}
          {data?.pullRequests && data.pullRequests.length > 0 ? (
            <>
              {data.keptAt && data.lastWord === "ok" && !data.taskOpen ? <p className="muted">{sdk.t("asOf", { age: sdk.time.ago(data.keptAt, now) })}</p> : null}
              <ul className="list stack" data-testid="bb-list">
                {data.pullRequests.map((p) => (
                  <li key={p.id} className="stack">
                    <div className="cluster">
                      <span className="mono">#{p.id}</span>
                      <strong>{p.title ?? ""}</strong>
                      {p.state ? <Chip>{sdk.t(`state.${p.state}`)}</Chip> : null}
                      {p.url ? <ExternalLink href={p.url} label={sdk.t("open")} aria={`${sdk.t("open")}: #${p.id}`} /> : null}
                    </div>
                    <p className="muted">
                      {[p.author, p.source && p.target ? `${p.source} → ${p.target}` : (p.source ?? p.target), p.updated || p.created ? sdk.t("pr.updated", { age: sdk.time.ago(p.updated ?? p.created, now) }) : null]
                        .filter(Boolean)
                        .join(" · ")}
                    </p>
                  </li>
                ))}
              </ul>
            </>
          ) : null}
        </Card.Body>
      </Card>
      <Settings sdk={sdk} slug={slug} />
    </div>
  );
}

/* The settings of this plugin, in the tab (an admin couples the project; everyone sees what twg acts with, on this computer). */
function Settings({ sdk, slug }: ProjectTabProps) {
  const qc = useQueryClient();
  const repoKey = ["plugin", sdk.id, "repo", slug];
  const hereKey = ["plugin", sdk.id, "machine", slug];
  const prsKey = ["plugin", sdk.id, "prs", slug];
  const repo = useQuery({ queryKey: repoKey, queryFn: () => sdk.api.get<{ repo: { workspace: string; repo: string } | null }>(`/projects/${slug}/repo`) });
  const here = useQuery({ queryKey: hereKey, queryFn: () => sdk.api.get<ThisComputer>(`/projects/${slug}/machine`) });
  const admin = here.data?.canChange === true;
  const [workspace, setWorkspace] = useState<string | null>(null);
  const [name, setName] = useState<string | null>(null);
  const ws = workspace ?? repo.data?.repo?.workspace ?? "";
  const rp = name ?? repo.data?.repo?.repo ?? "";
  const valid = NAME.test(ws) && NAME.test(rp);
  const saveRepo = useMutation({
    mutationFn: () => sdk.api.put(`/projects/${slug}/repo`, { workspace: ws, repo: rp }),
    onSuccess: () => {
      setWorkspace(null);
      setName(null);
      void qc.invalidateQueries({ queryKey: repoKey });
      void qc.invalidateQueries({ queryKey: prsKey });
    },
  });
  const state = (installed: boolean | null | undefined) => sdk.t(installed === true ? "settings.twg.installed" : installed === false ? "settings.twg.missing" : "settings.twg.unknown");
  return (
    <Card as="section" aria-labelledby="bb-settings-title" data-testid="bb-settings">
      <Card.Header title={sdk.t("settings.title")} titleId="bb-settings-title" headingLevel={3} />
      <Card.Body className="stack">
        <p className="muted">{sdk.t("settings.reach")}</p>
        {here.data?.thisComputer ? (
          <p data-testid="bb-here">
            {sdk.t("settings.twg.here", { state: state(here.data.thisComputer.twgInstalled) })}
            {here.data.thisComputer.twgInstalled === false ? <> <ExternalLink href={TWG_URL} label={sdk.t("note.twg_get")} /></> : null}
          </p>
        ) : null}
        {!admin ? (
          <p className="muted">{sdk.t("settings.adminOnly")}</p>
        ) : (
          <section className="stack" aria-labelledby="bb-repo-title">
            <h3 className="label" id="bb-repo-title">{sdk.t("settings.repo.title")}</h3>
            {repo.data?.repo ? <p className="muted">{sdk.t("settings.repo.current", repo.data.repo)}</p> : null}
            <Field label={sdk.t("settings.repo.workspace")} value={ws} maxLength={62} onChange={(e) => setWorkspace(e.target.value)} hint={sdk.t("settings.repo.hint")} />
            <Field label={sdk.t("settings.repo.repo")} value={rp} maxLength={62} onChange={(e) => setName(e.target.value)} error={saveRepo.isError ? sdk.t("settings.repo.failed") : undefined} />
            <div className="cluster">
              <Button onClick={() => saveRepo.mutate()} disabled={!valid || saveRepo.isPending}>{sdk.t("settings.repo.save")}</Button>
              {saveRepo.isSuccess ? <span role="status" className="muted">{sdk.t("settings.repo.saved")}</span> : null}
            </div>
          </section>
        )}
      </Card.Body>
    </Card>
  );
}

const bitbucket: PluginWeb = {
  projectTabs: [{ id: "pull-requests", label: "tab", Component: PullRequests }],
};
export default bitbucket;
