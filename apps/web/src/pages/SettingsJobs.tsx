/* /settings/jobs (admin): the desktop app's three background jobs in fixed words (CL-297 S8). Polls GET /api/desktop/jobs every 5 s while open.
   The page shows a job's name, its state, one sentence for the state, when it started and how often it restarted. It never shows a pid, a path,
   an argument, a log line or a key: the API does not send them. Compositions of the five primitives. */
import { useDesktopJobs } from "../api/desktop";
import type { JobOut } from "../api/desktopTypes";
import { Button, Card, Chip } from "../components/primitives";
import AdminOnly from "../components/settings/AdminOnly";
import { checkOf, JOB_FILE_TEXTS, JOB_NAMES, JOB_REASONS, JOB_ROLES, JOB_STATES } from "../components/tools/jobsModel";
import { useNow } from "../components/tools/HostCard";
import { LoadError } from "../components/LoadError";
import { useT } from "../i18n";
import { useSession } from "../state/session";
import "../components/tools/tools.css";
import { formatAgo } from "../lib/time";

function JobRow({ job, now }: { job: JobOut; now: number }) {
  const { t } = useT();
  const ago = job.since ? formatAgo(t, new Date(job.since * 1000).toISOString(), { kind: "age", sentence: true, now }) : null;
  const facts = [
    ago ? t("jobs.running.since", { age: ago }) : null,
    job.restarts > 0 ? t(job.restarts === 1 ? "jobs.restarts.one" : "jobs.restarts", { n: job.restarts }) : null,
    job.lastExit !== null && job.lastExit !== 0 ? t("jobs.last.exit", { code: job.lastExit }) : null,
  ].filter(Boolean);
  return <li data-testid={`job-${job.name}`} data-state={job.state}>
    <div className="check-row">
      <span className="check-name">{t(JOB_NAMES[job.name]!)}<small>{t(JOB_ROLES[job.name]!)}</small>{job.reason ? <small data-testid="job-reason">{t(JOB_REASONS[job.reason])}</small> : null}</span>
      <Chip.Check state={checkOf(job.state)}>{t(JOB_STATES[job.state])}</Chip.Check>
      <span className="check-meta check-meta-wrap">{facts.join(" · ")}</span>
      <span />
    </div>
  </li>;
}

export default function SettingsJobsPage() {
  const { t } = useT();
  const { isAdmin } = useSession();
  const jobs = useDesktopJobs(isAdmin);
  const now = useNow(5_000);
  const data = jobs.data;
  return (
    <AdminOnly>
      <section data-testid="settings-jobs" aria-label={t("jobs.page")}>
        <p className="subtle jobs-intro">{t("jobs.intro")}</p>
        {jobs.isError ? <LoadError query={jobs} what={t("jobs.loadError")} />
          : !data ? <p role="status">{t("common.loading")}</p>
          : <div className="tools-view">
              {data.updater === "off" ? <Card data-testid="jobs-updater-off"><Card.Body><p role="status">{t("jobs.updater.off")}</p></Card.Body></Card> : null}
              {data.file !== "ok" ? <Card data-testid="jobs-unavailable"><Card.Body><p>{t(JOB_FILE_TEXTS[data.file]!)}</p></Card.Body></Card>
                : <Card as="section" aria-label={t("jobs.list")}>
                    <ul className="list check-list" aria-label={t("jobs.list")}>{data.jobs.map((job) => <JobRow key={job.name} job={job} now={now} />)}</ul>
                  </Card>}
            </div>}
        <p className="subtle jobs-doctor">{t("jobs.doctor")} <Button variant="link" size="sm" to="/settings/computers">{t("jobs.doctor.link")}</Button></p>
      </section>
    </AdminOnly>
  );
}
