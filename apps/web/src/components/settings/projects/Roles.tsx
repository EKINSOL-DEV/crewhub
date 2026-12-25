/* Project settings, Roles: who holds which role in this project, and giving or taking one. A change is previewed first and bound to what the preview showed; when
   something changed meanwhile the server refuses it, and the dialog previews again. A person can lose here what follows from their
   account; what follows from the place of an agent (a member, the lead) is shown and cannot be taken away here. Primitives only: Card (and its dialog), Chip, Menu, Button. */
import { useEffect, useId, useState } from "react";
import { ApiError } from "../../../api/client";
import { useRoleContents } from "../../../api/roleContents";
import { useChangeRole, usePreviewRole, useProjectRoles, type RoleChange } from "../../../api/projectRoles";
import type { HeldRole, RoleAccount, RoleChangePreviewResponse, RoleContentsHistory, RoleHistoryChange, RoleHistoryEntry } from "../../../api/types";
import { useT } from "../../../i18n";
import { Avatar } from "../../Avatar";
import { Button, Card, Chip, Menu, type MenuItem } from "../../primitives";
import { useCardDialog } from "../../primitives/useCardDialog";
import { Time } from "../../Time";
import { useToast } from "../../Toast";
import { RoleContents } from "./RoleContents";
import { useRoleWords, useSentence } from "./roleWords";

/* What every ordinary person has from their account. */
const STANDARD = new Set(["contributor", "planner", "reviewer"]);

function RoleDialog({ slug, account, change, onClose }: { slug: string; account: RoleAccount; change: RoleChange; onClose: () => void }) {
  const { t } = useT();
  const { toast } = useToast();
  const titleId = useId();
  const preview = usePreviewRole(slug);
  const confirm = useChangeRole(slug);
  const line = useSentence(useRoleWords(useRoleContents(slug).data));
  const dialog = useCardDialog({ onClose, dismiss: !confirm.isPending, initialFocus: "dialog" });
  const [plan, setPlan] = useState<RoleChangePreviewResponse | null>(null);
  const [refusal, setRefusal] = useState<string | null>(null);
  /* A refusal is the server's own sentence; only "something changed" is ours, because the page then previews again. */
  const sentence = (e: unknown, lost: string) => (e instanceof ApiError && e.code === "stale" ? t("projectRoles.err.stale") : e instanceof ApiError && e.status >= 400 && e.status < 500 ? e.message : t(lost));
  const load = () => {
    setPlan(null);
    preview.mutate(change, { onSuccess: setPlan, onError: (e) => setRefusal(sentence(e, "projectRoles.err.preview")) });
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps -- one preview when the dialog opens
  useEffect(load, []);
  const give = change.change === "give";
  const names = { role: t(`accessRole.${change.role}`), name: account.displayName };
  const run = () => {
    if (!plan || confirm.isPending) return;
    setRefusal(null);
    confirm.mutate({ ...change, hash: plan.hash }, {
      onSuccess: () => {
        toast(t(give ? "projectRoles.done.give" : "projectRoles.done.take", names));
        onClose();
      },
      onError: (e) => {
        setRefusal(sentence(e, "projectRoles.err.unsure"));
        if (e instanceof ApiError && e.code === "stale") {
          dialog.ref.current?.focus(); /* the button that had the focus is off while it previews again */
          load();
        }
      },
    });
  };
  const changed = new Set(plan ? (give ? plan.gains : plan.loses) : []);
  /* The actions, and the moves of a ticket that a rule of this project opens or closes for this account. */
  const effect = [
    ...(plan?.actions ?? []).map((a) => ({ id: a.id, name: a.name, more: a.more ? a.summary : "", after: a.after })),
    ...(plan?.transitions ?? []).map((m) => ({ id: m.id, name: line(m.id), more: "", after: m.after })),
  ].filter((x) => changed.has(x.id));
  return (
    <dialog {...dialog} tabIndex={-1} className="card-dialog" aria-labelledby={titleId} data-testid="role-dialog">
      <Card>
        <Card.Header title={t(give ? "projectRoles.title.give" : "projectRoles.title.take", names)} titleId={titleId} />
        <Card.Body className="stack">
          <p>{names.role}: {t(`accessRole.about.${change.role}`)}</p>
          {refusal ? <p role="alert">{refusal}</p> : null}
          {preview.isPending ? <p className="muted" role="status">{t("projectRoles.checking")}</p> : null}
          {plan ? (
            <>
              {!plan.inForce ? <p><Chip tone="warn" className="chip-wrap">{t(plan.inForce === null ? "projectRoles.cannotRead" : plan.agentsAsked ? "projectRoles.inactive.changeAgents" : "projectRoles.inactive.change", names)}</Chip></p> : null}
              {plan.yourself ? <p><Chip tone="warn" className="chip-wrap">{t("projectRoles.self")}</Chip></p> : null}
              {plan.stays ? <p>{t("projectRoles.stays.agent", names)}</p> : null}
              {plan.agentsAsked ? <p>{t(`projectRoles.agents.${plan.agentsAsked}`, names)}</p> : null}
              {!give && account.kind === "person" && STANDARD.has(change.role) ? (
                <>
                  {change.role === "contributor" && account.roles.some((r) => r.role === "planner") ? <p>{t("projectRoles.take.planner", names)}</p> : null}
                  <p>{t("projectRoles.take.here", names)}</p>
                  <p>{t("projectRoles.take.work", names)}</p>
                </>
              ) : null}
              {effect.length > 0 ? (
                <section>
                  <h3 className="help-group-title">{t(give ? "projectRoles.gains" : "projectRoles.loses", names)}</h3>
                  <ul>{effect.map((x) => <li key={x.id}>{x.after === "conditional" ? t("projectRoles.sometimes", { what: x.name }) : x.name}{x.more ? <div className="hint">{x.more}</div> : null}</li>)}</ul>
                </section>
              ) : plan.actions === null ? <p>{t("projectRoles.unknown", names)}</p> : !plan.stays ? <p>{t("projectRoles.same", names)}</p> : null}
            </>
          ) : null}
        </Card.Body>
        <Card.Footer className="cluster">
          <Button variant={give ? "primary" : "danger"} disabled={!plan || confirm.isPending} onClick={run}>{t(give ? "projectRoles.go.give" : "projectRoles.go.take")}</Button>
          <Button variant="ghost" disabled={confirm.isPending} onClick={onClose}>{t("common.cancel")}</Button>
        </Card.Footer>
      </Card>
    </dialog>
  );
}

function AccountRow({ account, inForce, firstVersion, closed, onChange }: { account: RoleAccount; inForce: boolean | null; firstVersion: boolean; closed: boolean; onChange: (change: RoleChange) => void }) {
  const { t } = useT();
  const label = (role: string) => t(`accessRole.${role}`);
  const byHand = account.roles.filter((r) => r.byHand);
  const lead = account.roles.filter((r) => !r.byHand && r.source === "auto");
  /* One line per role, also when it comes from two sources: taking it away ends both. */
  const taking = [...new Map(account.roles.filter((r) => r.byHand || r.source === "standard").map((r) => [r.role, r])).values()];
  const standing = account.roles.filter((r) => !r.byHand && r.source !== "auto");
  const names = (rows: HeldRole[]) => rows.map((r) => label(r.role)).join(", ");
  /* Without a role: what that means for this kind of account. An account that is off can do nothing at all, and the first version still gives people and agents their roles. */
  const without = account.kind === null || account.disabled ? null : account.kind === "admin" || account.kind === "requester" ? account.kind : !firstVersion || inForce === null ? null : inForce ? "now" : "later";
  const pick = (change: "give" | "take", role: string) => () => onChange({ principalId: account.id, role, change });
  /* Giving is closed in an archived project and in one without a first version; taking away always stays possible. */
  const give = closed ? [] : account.mayBeGiven;
  const keptAway = account.keptAway.filter((role) => give.includes(role)); /* the sentence says that it can be given again */
  const items: MenuItem[] = [
    ...(give.length > 0 ? [{ group: t("projectRoles.give") }, ...give.map((role): MenuItem => ({ label: label(role), hint: t(`accessRole.about.${role}`), onSelect: pick("give", role) }))] : []),
    ...(taking.length > 0 ? [{ group: t("projectRoles.take") }, ...taking.map((r): MenuItem => ({ label: label(r.role), hint: r.whyNot ?? undefined, disabled: !r.canBeTaken, danger: r.canBeTaken, onSelect: pick("take", r.role) }))] : []),
  ];
  return (
    <tr data-testid={`role-row-${account.id}`}>
      <td data-label={t("projectRoles.colWho")}>
        <span className="cluster">
          <span className="actor"><Avatar kind={account.kind === "agent" ? "agent" : "user"} name={account.displayName} size="xs" /><span className="actor-name">{account.displayName}</span></span>
          {account.kind ? <Chip>{t(`projectRoles.kind.${account.kind}`)}</Chip> : null}
          {account.yourself ? <Chip>{t("projectRoles.you")}</Chip> : null}
          {account.disabled ? <Chip tone="warn">{t("projectRoles.disabled")}</Chip> : null}
        </span>
      </td>
      <td data-label={t("projectRoles.colRoles")}>
        <span className="project-roles">
          {byHand.length > 0 ? <span className="cluster">{byHand.map((r) => <Chip key={`${r.role} ${r.source}`}>{r.counts ? label(r.role) : t("projectRoles.idle", { role: label(r.role) })}</Chip>)}</span> : null}
          {standing.length > 0 ? <span className="subtle">{t(account.kind === "agent" ? "projectRoles.from.agent" : "projectRoles.from.user", { roles: names(standing) })}</span> : null}
          {lead.length > 0 ? <span className="subtle">{t("projectRoles.from.lead", { roles: names(lead) })}</span> : null}
          {account.roles.length === 0 ? <><span>{t("projectRoles.none")}</span>{without ? <span className="subtle">{t(`projectRoles.none.${without}`)}</span> : null}</> : null}
          {keptAway.length > 0 ? <span className="subtle">{t("projectRoles.keptAway", { roles: keptAway.map(label).join(", ") })}</span> : null}
        </span>
      </td>
      <td>{items.length > 0 ? <Menu name={t("projectRoles.change", { name: account.displayName })} trigger={{ label: t("projectRoles.changeShort"), ariaLabel: t("projectRoles.change", { name: account.displayName }) }} items={items} /> : null}</td>
    </tr>
  );
}

const FIRST = new Set(["seed", "new_project"]);
const CHOSEN = new Set(["save", "conversion"]); /* a person chose these roles */
const FOLLOWED = new Set(["marking", "compat", "lead_triage"]); /* the roles changed because the account, its projects or the lead did */

/** One saved change. A kind this page does not know shows who, when and the note. */
function HistoryEntry({ entry, slug }: { entry: RoleHistoryEntry; slug: string }) {
  const { t } = useT();
  const contents = useRoleContents(slug).data;
  const words = useRoleWords(contents);
  const by = entry.savedByName;
  const line = (c: RoleHistoryChange) => {
    const key = FOLLOWED.has(entry.kind) ? `followed.${c.change}` : c.change + (c.principalId === entry.savedBy ? "Self" : "");
    return t(`projectRoles.history.${key}`, { by, name: c.displayName, role: t(`accessRole.${c.role}`) });
  };
  /* What a role contains: what came and what went; null is the standard. For a move: what it needs from then on. */
  const made = (c: RoleContentsHistory) => {
    if (c.what === "change") return c.after === null ? t("projectRoles.history.moveBack", { by, move: words(c.name) }) : t("projectRoles.history.move", { by, move: words(c.name), needs: c.after.map(words).join(", ") });
    const role = t(`accessRole.${c.name}`);
    if (c.after === null) return t("projectRoles.history.roleBack", { by, role });
    const standard = contents?.roles.find((r) => r.id === c.name)?.standard ?? [];
    const before = c.before ?? standard, after = c.after;
    const names = (ids: string[]) => [...new Set(ids.map(words))]; /* without the contents every one has the same words */
    const came = names(after.filter((id) => !before.includes(id))), went = names(before.filter((id) => !after.includes(id)));
    return [t("projectRoles.history.contents", { by, role }), came.length > 0 ? t("projectRoles.history.came", { what: came.join("; ") }) : "", went.length > 0 ? t("projectRoles.history.went", { what: went.join("; ") }) : ""].filter(Boolean).join(" ");
  };
  /* One role that ended from two sources is one line. */
  const lines = CHOSEN.has(entry.kind) || FOLLOWED.has(entry.kind) ? [...new Set(entry.changes.map(line))] : entry.contents.map(made);
  const what = lines.length > 0 ? lines : [t(FIRST.has(entry.kind) ? "projectRoles.history.first" : "projectRoles.history.other", { by })];
  return (
    <li className="event-line">
      <span>
        {what.map((text, i) => <span key={text}>{i > 0 ? <br /> : null}{text}</span>)} · <Time iso={entry.savedAt} />
        {(lines.length === 0 || entry.contents.length > 0) && entry.note ? <><br /><span className="subtle">{entry.note}</span></> : null}
      </span>
    </li>
  );
}

function RoleHistory({ entries, slug }: { entries: RoleHistoryEntry[]; slug: string }) {
  const { t } = useT();
  return (
    <Card as="section" aria-labelledby="role-history-title">
      <Card.Header title={t("projectRoles.history")} titleId="role-history-title" />
      {entries.length === 0 ? <Card.State>{t("projectRoles.history.empty")}</Card.State> : <Card.Body><ol className="thread" aria-labelledby="role-history-title">{entries.map((entry) => <HistoryEntry key={entry.revision} entry={entry} slug={slug} />)}</ol></Card.Body>}
    </Card>
  );
}

export function Roles({ slug, readOnly }: { slug: string; readOnly: boolean }) {
  const { t } = useT();
  const q = useProjectRoles(slug);
  const [change, setChange] = useState<RoleChange | null>(null);
  const data = q.data;
  const account = data?.accounts.find((a) => a.id === change?.principalId);
  /* While the roles do nothing: what somebody can prepare here. Without a first version one sentence says it all. */
  const nothingYet = data?.inForce === false && !data.firstVersion && !readOnly;
  const inactive = nothingYet ? "projectRoles.inactive.none" : readOnly ? "projectRoles.inactive.archived" : "projectRoles.inactive";
  return (
    <>
      <Card as="section" aria-labelledby="roles-title" data-testid="project-roles">
        <Card.Header title={t("projectRoles.title")} titleId="roles-title" />
        {q.isPending ? <Card.State role="status">{t("common.loading")}</Card.State> : null}
        {q.isError ? <Card.State role="alert">{t("projectRoles.loadError")}</Card.State> : null}
        {data ? (
          <>
            <Card.Body className="stack">
              <p>{t(data.inForce === null ? "projectRoles.cannotRead" : data.inForce ? "projectRoles.intro" : inactive)}</p>
              {data.closed && !nothingYet ? <p>{data.closed.replace(/[.]?$/, ".")}</p> : null}
              {data.leadTriageMissing ? <p><Chip tone="warn" className="chip-wrap">{data.leadTriageMissing}</Chip></p> : null}
              <p className="muted">{t("projectRoles.elsewhere")}</p>
            </Card.Body>
            <div className="table-wrap">
              <table className="table table-stack roles-table" aria-labelledby="roles-title">
                <thead><tr><th>{t("projectRoles.colWho")}</th><th>{t("projectRoles.colRoles")}</th><th><span className="sr-only">{t("projectRoles.changeShort")}</span></th></tr></thead>
                <tbody>{data.accounts.map((a) => <AccountRow key={a.id} account={a} inForce={data.inForce} firstVersion={data.firstVersion} closed={readOnly || data.closed !== null} onChange={setChange} />)}</tbody>
              </table>
            </div>
          </>
        ) : null}
      </Card>
      <RoleContents slug={slug} accounts={data?.firstVersion ? data.accounts : undefined} />
      {data ? <RoleHistory entries={data.history} slug={slug} /> : null}
      {change && account ? <RoleDialog slug={slug} account={account} change={change} onClose={() => setChange(null)} /> : null}
    </>
  );
}
