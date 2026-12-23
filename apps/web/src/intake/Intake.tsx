/** One Intake view of one project. The server says which views this person has. */
import { useContext, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, intakeRefusal } from "../api/client";
import type { IntakeClient } from "../api/intake";
import { Button } from "../components/primitives";
import { useT } from "../i18n";
import { Inbox, Requests, Review } from "./Requests";
import { Closed } from "./Closed";
import { IntakeAccess } from "./Directory";
import { Prompts } from "./Prompts";
import { OwnerNotices } from "./OwnerNotices";
import { Policies, Visibility } from "./Settings";
import "./intake.css";

type Page = { name: "requests" | "inbox" | "policies" | "visibility" | "prompts" } | { name: "review"; requestId: string };
type Task = (api: IntakeClient) => Promise<unknown>;
export type Work = { busy: boolean; upload: IntakeClient["upload"]; run: (task: Task, form?: HTMLFormElement, success?: string) => void };

async function load(api: IntakeClient, page: Page) {
  switch (page.name) {
    case "requests": {
      const { requests: rows, unreadable } = await api.own();
      return { name: page.name, rows, unreadable } as const;
    }
    case "inbox": {
      const { requests: rows, unreadable, damaged } = await api.inbox();
      return { name: page.name, rows, unreadable, damaged } as const;
    }
    case "review": return { name: page.name, proposal: await api.review(page.requestId) } as const;
    case "prompts": return { name: page.name, settings: await api.prompts() } as const;
    case "policies": return { name: page.name, versions: await api.history() } as const;
    case "visibility": return { name: page.name, current: await api.visibility() } as const;
  }
}

function Body({ api, data, work, reload }: {
  api: IntakeClient; data: Awaited<ReturnType<typeof load>>; work: Work; reload: number;
}) {
  switch (data.name) {
    case "requests": return <Requests rows={data.rows} unreadable={data.unreadable} work={work} />;
    case "inbox": return <><Inbox rows={data.rows} unreadable={data.unreadable} damaged={data.damaged} work={work} /><Closed api={api} /></>;
    case "review": return <Review proposal={data.proposal} work={work} />;
    case "prompts": return <Prompts key={data.settings.versions.at(-1)?.revision} settings={data.settings} work={work} reload={reload} />;
    case "policies": return <Policies key={data.versions.at(-1)?.revision} versions={data.versions} work={work} />;
    case "visibility": return <Visibility key={data.current.revision + " " + data.current.opened} current={data.current} work={work} />;
  }
}

function ActiveView({ api, page, identity, onAnswered }: { api: IntakeClient; page: Page; identity: string; onAnswered?: (said: string) => void }) {
  const { t } = useT();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [rule, setRule] = useState<string | null>(null);
  const [saved, setSaved] = useState("");
  const [answered, setAnswered] = useState<{ revision: number; said: string }>();
  const [reload, setReload] = useState(0);
  const queries = useQueryClient();
  const result = useQuery({
    queryKey: ["intake", identity],
    queryFn: () => load(api, page),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: page.name === "inbox",
    refetchInterval: (query) => {
      const current = query.state.data;
      // Only a visible queue awaiting lead advice needs a refresh. The
      // server decides when a deadline expires, using its own clock.
      if (pending || query.state.status !== "success" || current?.name !== "inbox") return false;
      if (current.rows.some((row) => row.request.gone.traces)) return 10_000;
      return current.rows.some((row) => row.leadState === "waiting") ? 30_000 : false;
    },
  });
  const busy = pending || result.isFetching;
  const work: Work = {
    busy,
    upload: api.upload,
    async run(task, form, success = "intake.saved") {
      if (busy) return;
      setPending(true);
      setError("");
      setRule(null);
      setSaved("");
      try {
        await task(api);
        form?.reset();
        if (result.data?.name === "review") {
          setAnswered({ revision: result.data.proposal.scope.revision, said: success });
          onAnswered?.(success);
          void queries.invalidateQueries({ queryKey: ["intake-navigation"] });
        } else {
          setSaved(success);
          if (success) await result.refetch();
          // The numbers of the project, at the tab and before publishing, and what is closed
          for (const key of ["intake-navigation", "intake-closed"]) void queries.invalidateQueries({ queryKey: [key] });
        }
      } catch (problem) {
        const code = problem instanceof ApiError ? problem.code : "";
        // The second person: nothing was said yet. First they read what is there now.
        if (page.name === "review" && (code === "version_conflict" || code === "not_found")) {
          setError(code === "version_conflict" ? "intake.review.changed" : "");
          await result.refetch();
          return;
        }
        setRule(intakeRefusal(problem));
        setError(code === "version_conflict" ? "intake.stale" : code === "rate_limited" ? "intake.many" : "intake.failed");
        if (problem instanceof ApiError && [401, 403, 404, 503].includes(problem.status)) await result.refetch();
      } finally {
        setPending(false);
      }
    },
  };
  const access = useContext(IntakeAccess);
  // A new proposal may arrive before the directory removes this review link.
  const said = result.data?.name === "review" && result.data.proposal.scope.revision === answered?.revision ? answered.said : null;
  const gone = page.name === "review" && result.error instanceof ApiError && result.error.code === "not_found";
  return <div className="stack intake-view">
    <div className="cluster">
      <h2>{t("intake." + page.name)}</h2>
      <Button disabled={busy} size="sm" onClick={() => {
        setError("");
        setRule(null);
        setSaved("");
        setReload((count) => count + 1);
        void result.refetch();
      }}>{t("pageError.reload")}</Button>
    </div>
    {access?.standstill && !error && <p role="status">{access.standstill}</p>}
    {access?.unmarked && <p role="status">{access.unmarked}</p>}
    {saved && <p role="status">{t(saved)}</p>}
    {error && <p role="alert">{rule ?? t(error)}</p>}
    {gone ? <p role="status">{t(answered?.said ?? "intake.review.gone")}</p>
      : result.isError ? <p role="alert">{t("intake.loadError")}</p>
      : result.isPending ? <p role="status">{t("common.loading")}</p>
        : said ? <p role="status">{t(said)}</p>
          : <Body api={api} data={result.data} work={work} reload={reload} />}
  </div>;
}

/** `onAnswered`: the second person answered. This page goes with its link, so what was said must stay outside it. */
export function Intake({ api, personId, page, onAnswered }: { api: IntakeClient | null; personId: string; page: Page | { name: "notices" }; onAnswered?: (said: string) => void }) {
  const { t } = useT();
  if (!api || !personId || !api.projectId) return <p role="status">{t("intake.unavailable")}</p>;
  const identity = JSON.stringify([personId, api.projectId, page]);
  if (page.name === "notices") return <OwnerNotices api={api} personId={personId} key={identity} />;
  return <ActiveView key={identity} api={api} page={page} identity={identity} onAnswered={onAnswered} />;
}
