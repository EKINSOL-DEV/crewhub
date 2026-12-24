/* Project page, Repos card (CL-26 T46): the project's GitHub repos. Each has a branch and a scheme (how it is versioned) that
   are edited in its row, and can be retired (never deleted) and brought back; "Show retired" lists the retired ones too. One
   live repo is the release target: the chip says which, "Make release target" moves it, "Clear" leaves the project without.
   The add form has the server's rules (repoRules.ts) and says what is wrong before it asks; `owner/name` pasted into the
   owner is split. Every save is a compare-and-swap: a repo on its own revision, the target on the project's. A save that
   lost (409) says so and reloads the list. crewhub never calls GitHub: the link is built here from the owner and the name. */
import { useState, type FormEvent } from "react";
import { ApiError } from "../../../api/client";
import type { ProjectOut, ReleaseScheme, RepoOut } from "../../../api/types";
import { useT } from "../../../i18n";
import { Icon } from "../../Icon";
import { Button, Card, Chip, Field } from "../../primitives";
import { ConfirmRow, useConfirm } from "../confirm";
import { useToast } from "../../Toast";
import { ChoiceMenu } from "./ChoiceMenu";
import { isConflict } from "../../../api/errors";
import { isTargetChanged, isTargetLocked, useRepoMutations, useRepos } from "../../../api/repos";
import { BRANCH_INPUT_MAX, DEFAULT_BRANCH, NAME_MAX, OWNER_MAX, branchOk, githubUrl, nameOk, ownerOk, splitPasted } from "./repoRules";

type Mutations = ReturnType<typeof useRepoMutations>;
type Translate = ReturnType<typeof useT>["t"];

/* Spelled out: a key built from a value is not checked against the table. */
const SCHEME: Record<ReleaseScheme, string> = { date: "project.repos.scheme.date", semver: "project.repos.scheme.semver" };
const BAD: Record<string, string> = { owner: "project.repos.bad.owner", name: "project.repos.bad.name", defaultBranch: "project.repos.bad.branch" };
const schemeChoices = (t: Translate) => (Object.keys(SCHEME) as ReleaseScheme[]).map((s) => ({ value: s, label: t(SCHEME[s]) }));

/** What a refused save says: the list was reloaded by the mutation, the admin reads why. */
function useRepoToasts() {
  const { t } = useT();
  const { toast, toastError } = useToast();
  return (e: unknown) => {
    if (isConflict(e) || isTargetChanged(e)) toast(t("project.repos.conflictTitle"), t("project.repos.conflictText"));
    else if (isTargetLocked(e)) toast(t("project.repos.lockedTitle"), t("error.release_target_locked"));
    else toastError(e);
  };
}

function RepoLink({ repo }: { repo: RepoOut }) {
  const { t } = useT();
  const href = githubUrl(repo.owner, repo.name);
  if (href === null) return <span className="cell-mono">{repo.owner}/{repo.name}</span>;
  return (
    <a className="repo-link" href={href} target="_blank" rel="noopener noreferrer">
      {repo.owner}/<wbr />{repo.name}
      <span className="sr-only"> {t("project.repos.open")}</span>
    </a>
  );
}

/* Remounted when the repo changes on the server (the `key` at the call site), so it starts from what the server holds. */
function RepoRow({ repo, m, readOnly, projectRevision }: { repo: RepoOut; m: Mutations; readOnly: boolean; projectRevision: number }) {
  const { t } = useT();
  const { toast } = useToast();
  const fail = useRepoToasts();
  const confirm = useConfirm();
  const [branch, setBranch] = useState(repo.defaultBranch);
  const name = repo.fullName;
  const retired = repo.retiredAt !== null;
  const busy = m.patch.isPending || m.retire.isPending || m.unretire.isPending || m.target.isPending;
  const off = readOnly || retired || busy;
  const dirty = branch !== repo.defaultBranch;
  const seen = { repo: name, branch: repo.defaultBranch }; // CL-947: the server refuses when it is something else by now
  const bad = dirty && !branchOk(branch);
  const save = (e: FormEvent) => {
    e.preventDefault();
    if (off || !dirty || bad) return;
    m.patch.mutate({ id: repo.id, revision: repo.revision, defaultBranch: branch, seen }, { onSuccess: () => toast(t("project.repos.saved", { name })), onError: fail });
  };
  const setScheme = (v: string | null) => {
    if (off) return;
    m.patch.mutate({ id: repo.id, revision: repo.revision, releaseScheme: v as ReleaseScheme | null }, { onSuccess: () => toast(t("project.repos.saved", { name })), onError: fail });
  };
  const choose = (repoId: string | null) =>
    m.target.mutate({ projectRevision, repoId, seen: repoId === null ? null : seen }, { onSuccess: () => toast(t(repoId === null ? "project.repos.targetCleared" : "project.repos.targetSet", { name })), onError: fail });
  return (
    <>
      <tr data-repo={name} data-repo-id={repo.id} data-retired={retired ? "" : undefined} data-target={repo.isReleaseTarget ? "" : undefined}>
        <td data-label={t("project.repos.col.repo")}>
          <span className="repo-name">
            <RepoLink repo={repo} />
            {retired ? <Chip data-testid="repo-retired">{t("project.repos.retired")}</Chip> : null}
          </span>
        </td>
        <td data-label={t("project.repos.col.branch")}>
          <form className="repo-cell" onSubmit={save} aria-label={t("project.repos.edit", { name })}>
            <Field
              label={t("project.repos.branchOf", { name })}
              hideLabel
              size="sm"
              className="repo-branch"
              controlClassName="cell-mono"
              maxLength={BRANCH_INPUT_MAX}
              spellCheck={false}
              autoCapitalize="off"
              value={branch}
              disabled={readOnly || retired}
              error={bad ? t("project.repos.bad.branch") : undefined}
              onChange={(e) => setBranch(e.target.value)}
            />
            <Button type="submit" size="sm" iconOnly icon={<Icon name="check" />} aria-label={t("project.repos.saveBranch", { name })} disabled={off || !dirty || bad} />
          </form>
        </td>
        <td data-label={t("project.repos.col.scheme")}>
          <ChoiceMenu label={t("project.repos.schemeOf", { name })} value={repo.releaseScheme} disabled={off} onChange={setScheme} choices={schemeChoices(t)} />
        </td>
        <td data-label={t("project.repos.col.target")}>
          {repo.isReleaseTarget ? (
            <span className="repo-cell">
              <Chip tone="warn" icon={<Icon name="star-filled" size="sm" />} data-testid="repo-target">{t("project.repos.target")}</Chip>
              <Button size="sm" variant="ghost" disabled={off} aria-label={t("project.repos.clearTarget", { name })} onClick={() => choose(null)}>{t("project.repos.clear")}</Button>
            </span>
          ) : retired ? null : (
            <Button size="sm" disabled={off} aria-label={t("project.repos.makeTarget", { name })} onClick={() => choose(repo.id)}>{t("project.repos.make")}</Button>
          )}
        </td>
        <td className="repo-actions">
          {retired ? (
            <Button size="sm" disabled={readOnly || busy} aria-label={t("project.repos.unretireOf", { name })} onClick={() => m.unretire.mutate({ id: repo.id, revision: repo.revision }, { onSuccess: () => toast(t("project.repos.unretired", { name })), onError: fail })}>
              {t("project.repos.unretire")}
            </Button>
          ) : confirm.open ? null : (
            <Button size="sm" ref={confirm.trigger} disabled={off} aria-label={t("project.repos.retireOf", { name })} onClick={confirm.ask}>{t("project.repos.retire")}</Button>
          )}
        </td>
      </tr>
      {confirm.open ? (
        /* the question has a line of its own under the repo: a row stays as wide as it was */
        <tr className="repo-confirm" data-repo={name}>
          <td colSpan={5}>
            <ConfirmRow
              confirm={confirm}
              question={t(repo.isReleaseTarget ? "project.repos.retireAskTarget" : "project.repos.retireAsk", { name })}
              disabled={busy}
              onConfirm={() => m.retire.mutate({ id: repo.id, revision: repo.revision }, { onSuccess: () => toast(t("project.repos.retiredDone", { name })), onError: fail })}
            />
          </td>
        </tr>
      ) : null}
    </>
  );
}

function AddRepo({ m, readOnly, onRetiredFound }: { m: Mutations; readOnly: boolean; onRetiredFound: () => void }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const [owner, setOwner] = useState("");
  const [name, setName] = useState("");
  const [branch, setBranch] = useState(DEFAULT_BRANCH);
  const [scheme, setScheme] = useState<ReleaseScheme | null>(null);
  /* what the server said about a field, until that field changes */
  const [refused, setRefused] = useState<{ field: string; text: string } | null>(null);
  const said = (field: string) => (refused?.field === field ? refused.text : undefined);
  const problem = {
    owner: owner !== "" && !ownerOk(owner) ? t("project.repos.bad.owner") : said("owner"),
    name: name !== "" && !nameOk(name) ? t("project.repos.bad.name") : said("name"),
    branch: !branchOk(branch) ? t("project.repos.bad.branch") : said("defaultBranch"),
  };
  const blocked = readOnly || m.create.isPending || !ownerOk(owner) || !nameOk(name) || !branchOk(branch);
  const typed = (field: string, set: (v: string) => void) => (v: string) => {
    if (refused?.field === field) setRefused(null);
    set(v);
  };
  const typeOwner = (v: string) => {
    const pasted = v.includes("/") ? splitPasted(v) : null;
    if (refused) setRefused(null);
    if (pasted) {
      setOwner(pasted.owner);
      setName(pasted.name);
      document.getElementById("repo-new-name")?.focus();
    } else setOwner(v);
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (blocked) return;
    const full = `${owner}/${name}`;
    m.create.mutate({ owner, name, defaultBranch: branch, releaseScheme: scheme }, {
      onSuccess: () => {
        toast(t("project.repos.added", { name: full }));
        setOwner("");
        setName("");
        setBranch(DEFAULT_BRANCH);
        setScheme(null);
        setRefused(null);
      },
      onError: (err) => {
        const detail = err instanceof ApiError && err.detail !== null && typeof err.detail === "object" ? (err.detail as Record<string, unknown>) : {};
        if (err instanceof ApiError && err.code === "exists") {
          setRefused({ field: "name", text: t("project.repos.exists") });
          onRetiredFound(); // it may be a retired one: the list shows it, with "Bring back"
        } else if (err instanceof ApiError && err.code === "validation_error" && typeof detail.field === "string" && detail.field in BAD) {
          setRefused({ field: detail.field, text: t(BAD[detail.field] ?? "") });
        } else toastError(err);
      },
    });
  };
  return (
    <Card.Body as="form" className="repo-create" onSubmit={submit} aria-label={t("project.repos.new")} data-testid="repo-create" noValidate>
      <h3>{t("project.repos.new")}</h3>
      <div className="repo-create-fields">
        <Field label={t("project.repos.owner")} id="repo-new-owner" className="field-grow" controlClassName="cell-mono" maxLength={200} spellCheck={false} autoCapitalize="off" autoComplete="off"
          hint={t("project.repos.ownerHint", { max: OWNER_MAX })} error={problem.owner} value={owner} disabled={readOnly} onChange={(e) => typeOwner(e.target.value)} />
        <Field label={t("project.repos.name")} id="repo-new-name" className="field-grow" controlClassName="cell-mono" maxLength={NAME_MAX + 100} spellCheck={false} autoCapitalize="off" autoComplete="off"
          hint={t("project.repos.nameHint", { max: NAME_MAX })} error={problem.name} value={name} disabled={readOnly} onChange={(e) => typed("name", setName)(e.target.value)} />
        <Field label={t("project.repos.branch")} id="repo-new-branch" controlClassName="cell-mono" maxLength={BRANCH_INPUT_MAX} spellCheck={false} autoCapitalize="off" autoComplete="off"
          hint={t("project.repos.branchHint")} error={problem.branch} value={branch} disabled={readOnly} onChange={(e) => typed("defaultBranch", setBranch)(e.target.value)} />
      </div>
      <div className="repo-create-foot">
        <ChoiceMenu label={t("project.repos.scheme")} value={scheme} disabled={readOnly} onChange={(v) => setScheme(v as ReleaseScheme | null)} choices={schemeChoices(t)} />
        <Button variant="primary" type="submit" disabled={blocked}>{t("project.repos.add")}</Button>
      </div>
    </Card.Body>
  );
}

export function ReposCard({ project, readOnly }: { project: ProjectOut; readOnly: boolean }) {
  const { t } = useT();
  const [showRetired, setShowRetired] = useState(false);
  const q = useRepos(project.slug, showRetired);
  const m = useRepoMutations(project.slug, showRetired);
  const repos = q.data?.repos ?? [];
  /* the newest revision of the project this page knows: its own copy or the one that came with the repos */
  const projectRevision = Math.max(project.revision, q.data?.projectRevision ?? 0);
  return (
    <Card as="section" aria-labelledby="repos-title" data-testid="project-repos">
      <Card.Header title={t("project.repos")} titleId="repos-title" />
      <Card.State>{t("project.repos.help")}</Card.State>
      <Card.Body className="repo-toolbar">
        <Field control="checkbox" label={t("project.repos.showRetired")} checked={showRetired} onChange={(e) => setShowRetired(e.target.checked)} />
      </Card.Body>
      {q.isPending ? <Card.State role="status">{t("common.loading")}</Card.State> : null}
      {q.isError ? <Card.State role="alert">{t("project.repos.loadError")}</Card.State> : null}
      {q.data ? (
        repos.length === 0 ? (
          <Card.State data-testid="repos-empty">{t(showRetired ? "project.repos.emptyAll" : "project.repos.empty")}</Card.State>
        ) : (
          <div className="table-wrap">
            <table className="table table-stack repos-table" aria-labelledby="repos-title">
              <thead>
                <tr>
                  <th>{t("project.repos.col.repo")}</th>
                  <th>{t("project.repos.col.branch")}</th>
                  <th>{t("project.repos.col.scheme")}</th>
                  <th>{t("project.repos.col.target")}</th>
                  <th><span className="sr-only">{t("project.repos.col.actions")}</span></th>
                </tr>
              </thead>
              <tbody>
                {repos.map((r) => <RepoRow key={`${r.id}:${r.revision}`} repo={r} m={m} readOnly={readOnly} projectRevision={projectRevision} />)}
              </tbody>
            </table>
          </div>
        )
      ) : null}
      <AddRepo m={m} readOnly={readOnly} onRetiredFound={() => setShowRetired(true)} />
    </Card>
  );
}
