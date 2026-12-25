/* Each server response describes the actions available to this session on one project and channel. */
import { useState } from "react";
import { ApiError } from "../api/client";
import { useDecidePluginAccess, usePluginReviews } from "../api/plugins";
import type { PluginDecisionRequest, PluginReviewOut, PluginScopeOut, ProjectOut } from "../api/types";
import { useToast } from "../components/Toast";
import { Button, Card, Chip, Field } from "../components/primitives";
import { useT } from "../i18n";

type Decision = PluginDecisionRequest["decision"];
type Project = Pick<ProjectOut, "name" | "slug">;

export function projectLabel(t: ReturnType<typeof useT>["t"], { name, slug }: Project) {
  return t("plugins.projectLabel", { name, slug });
}

function Scope({ scope, heading }: { scope: PluginScopeOut; heading: string }) {
  const { t } = useT();
  return (
    <div className="plugin-scope">
      <h4>{heading}</h4>
      <p>{t("plugins.review.version", { title: scope.title, version: scope.version })}</p>
      {scope.permissions.length > 0 && (
        <ul>
          {scope.permissions.map((rule) => (
            <li key={JSON.stringify([rule.action, rule.status])}>
              <strong>{rule.action}</strong>
              {rule.status && <Chip>{t(`status.${rule.status}`)}</Chip>}
              {rule.guards.length > 0 && <p>{t("plugins.review.guards", { list: rule.guards.join(", ") })}</p>}
              {rule.required.length > 0 && <p>{t("plugins.review.required", { list: rule.required.join(", ") })}</p>}
            </li>
          ))}
        </ul>
      )}
      {scope.beforeDisable && <p>{t("plugins.review.disable", { guard: scope.beforeDisable })}</p>}
      {scope.listens && <p>{t("plugins.review.listens")}</p>}
      {scope.hooksRange && <p>{t("plugins.review.hooks", { range: scope.hooksRange })}</p>}
      {Object.entries(scope.prerequisites).map(([feature, range]) => (
        <p key={feature}>{t("plugins.review.requires", { feature, range })}</p>
      ))}
      {scope.hosts.length > 0 && <p>{t("plugins.review.hosts", { list: scope.hosts.join(", ") })}</p>}
      {scope.installationWide.length > 0 && <p>{t("plugins.review.routes", { list: scope.installationWide.join(", ") })}</p>}
      {scope.secretNames.length > 0 && <p>{t("plugins.review.secrets", { list: scope.secretNames.join(", ") })}</p>}
    </div>
  );
}

/* What a broken check does, where the owner says yes: a required one keeps refusing, any other gives up. */
function WhenItFails({ scope }: { scope: PluginScopeOut }) {
  const { t } = useT();
  const required = [...new Set(scope.permissions.filter((rule) => rule.required.length > 0).map((rule) => rule.action))];
  const others = scope.permissions.some((rule) => rule.guards.some((name) => !rule.required.includes(name)));
  return (
    <>
      {required.length > 0 && <p>{t("plugins.review.confirm.holds", { list: required.join(", ") })}</p>}
      {others && <p>{t(required.length > 0 ? "plugins.review.confirm.gives_up.others" : "plugins.review.confirm.gives_up")}</p>}
    </>
  );
}

export function PluginReview({ row, project, busy, onDecision }: {
  row: PluginReviewOut;
  project: Project;
  busy: boolean;
  onDecision: (decision: Decision) => void;
}) {
  const { t } = useT();
  const [choice, setChoice] = useState<Decision | null>(null);
  const title = t("plugins.review.target", { plugin: row.pluginId, channel: row.channel, project: projectLabel(t, project) });
  return (
    <section className="plugin-review" aria-label={title}>
      <h3>{title}</h3>
      <p>{t(`plugins.review.state.${row.state}`)}</p>
      {row.chooseAgain && <p>{t("plugins.review.chooseAgain")}</p>}
      <div className="plugin-review-scopes">
        {row.requested && <Scope scope={row.requested} heading={t("plugins.review.requested")} />}
        {row.approved && JSON.stringify(row.approved) !== JSON.stringify(row.requested) &&
          <Scope scope={row.approved} heading={t("plugins.review.previous")} />}
      </div>
      {choice && row.actions.includes(choice) ? (
        <>
          <p role="status">{t(`plugins.review.confirm.${choice}`, { target: title })}</p>
          {choice === "opt_in" && row.checksGiveUp && row.requested && <WhenItFails scope={row.requested} />}
          <div className="cluster">
            <Button disabled={busy} onClick={() => setChoice(null)}>{t("common.cancel")}</Button>
            <Button
              variant={choice === "withdraw" || choice === "revoke" ? "danger" : "primary"}
              disabled={busy}
              wrap
              onClick={() => { setChoice(null); onDecision(choice); }}
            >
              {t("plugins.review.confirm", { action: t(`plugins.review.action.${choice}`) })}
            </Button>
          </div>
        </>
      ) : (
        <div className="cluster">
          {row.actions.map((action) => (
            <Button key={action} disabled={busy} wrap onClick={() => setChoice(action)}>
              {t(`plugins.review.action.${action}`)}
            </Button>
          ))}
        </div>
      )}
    </section>
  );
}

function ProjectReviews({ project }: { project: Project }) {
  const { t } = useT();
  const { toast } = useToast();
  const query = usePluginReviews(project.slug);
  const change = useDecidePluginAccess(project.slug);
  if (query.isError) return (
    <div className="cluster">
      <p role="alert">{t("plugins.review.failed")}</p>
      <Button disabled={query.isFetching} onClick={() => void query.refetch()}>{t("pageError.reload")}</Button>
    </div>
  );
  if (query.isPending) return <p role="status">{t("common.loading")}</p>;
  if (!query.data.reviews.length) return <p className="muted">{t("plugins.review.none")}</p>;
  return query.data.reviews.map((row) => (
    <PluginReview
      key={`${row.pluginId}-${row.channel}-${row.revision}-${row.comparison}`}
      row={row}
      project={project}
      busy={change.isPending || query.isFetching}
      onDecision={(decision) => change.mutate({ row, decision }, {
        onSuccess: () => toast(t("plugins.review.saved", { plugin: row.pluginId, project: projectLabel(t, project) })),
        onError: (error) => toast(t(error instanceof ApiError && error.code === "version_conflict" ?
          "plugins.review.changed" : "plugins.review.saveFailed")),
      })}
    />
  ));
}

export function PluginReviews({ projects }: { projects: Project[] }) {
  const { t } = useT();
  const [slug, setSlug] = useState("");
  const project = projects.find((p) => p.slug === slug);
  if (!projects.length) return null;
  return (
    <Card as="section" aria-labelledby="plugin-permissions-title">
      <Card.Header title={t("plugins.review.title")} titleId="plugin-permissions-title" />
      <Card.Body className="plugin-review-body">
        <p className="muted">{t("plugins.review.intro")}</p>
        <Field control="select" label={t("plugins.review.project")} value={project?.slug ?? ""} onChange={(e) => setSlug(e.target.value)}>
          <option value="">{t("plugins.review.choose")}</option>
          {projects.map((p) => <option key={p.slug} value={p.slug}>{projectLabel(t, p)}</option>)}
        </Field>
        {project && <ProjectReviews key={project.slug} project={project} />}
      </Card.Body>
    </Card>
  );
}
