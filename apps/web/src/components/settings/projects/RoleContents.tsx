/* Project settings, Roles: what each role may do in this project beside the standard, and what each move of a ticket needs. A change is compared first (who gains, who
   loses, what nobody can do any more) and saved from there with a reason, bound to that comparison. Primitives only: Card (accordion and dialog), Chip, Field, Button. */
import { Fragment, useEffect, useId, useRef, useState, type FormEvent, type RefObject } from "react";
import { ApiError } from "../../../api/client";
import { useCompareContents, useRoleContents, useSaveContents } from "../../../api/roleContents";
import type { RoleAccount, RoleContents as Contents, RoleContentsAccount, RoleContentsPreviewRequest, RoleContentsPreviewResponse, RoleContentsResponse, StatusRule } from "../../../api/types";
import { useT } from "../../../i18n";
import { Button, Card, Chip, Field } from "../../primitives";
import { useCardDialog } from "../../primitives/useCardDialog";
import { useToast } from "../../Toast";
import { ActionNames } from "./ActionNames";
import { NOBODY, detailOf, useRoleWords, useSentence } from "./roleWords";

const FEW = 20; /* accounts shown at once in a comparison */
const EDIT_TEXT = "ticket.edit_text";
/** What a right brings along beside its own name. */
const ALSO: Record<string, string> = { "ticket.mark_ready": "roleContents.readyLabel", "milestone.members": "roleContents.alsoMembers", "release.draft": "roleContents.alsoDraft" };
/** A triager corrects an accepted ticket through these two: every ordinary person has them. */
const FOR_TRIAGERS = ["contributor", "planner"];
const same = (a: string[], b: string[]) => a.length === b.length && a.every((x) => b.includes(x));

/** A choice that is emptied when what it was made on changes, so it does not come back when that is as it was before. The card itself stays: open, and with the focus in it. */
function useDraft<T>(start: T, basis: string) {
  const [draft, setDraft] = useState({ basis, value: start });
  if (draft.basis !== basis) setDraft({ basis, value: start });
  return [draft.basis === basis ? draft.value : start, (value: T) => setDraft({ basis, value })] as const;
}

/** Out of a long list, straight to its buttons: hidden until the keyboard is on it. It stands before the list, and after what was changed last. */
function SkipList({ foot }: { foot: RefObject<HTMLDivElement | null> }) {
  const { t } = useT();
  return <Button size="sm" className="skip-list" onClick={() => (foot.current?.querySelector<HTMLElement>("button:enabled") ?? foot.current)?.focus()}>{t("roleContents.skip")}</Button>;
}

type Words = (id: string) => string;
type Details = (id: string) => string | undefined;

function AccountDifference({ account, words, details }: { account: RoleContentsAccount; words: Words; details: Details }) {
  const { t } = useT();
  const line = useSentence(words);
  const after = new Map([...account.actions, ...account.transitions].map((line) => [line.id, line.after]));
  const name: Words = (id) => (after.get(id) === "conditional" ? t("projectRoles.sometimes", { what: line(id) }) : line(id));
  return (
    <Card as="details" variant="accordion" data-testid={`compare-${account.id}`}>
      <Card.Summary className="contents-row" title={account.displayName}>
        {account.kind ? <Chip>{t(`projectRoles.kind.${account.kind}`)}</Chip> : null}
        {account.yourself ? <Chip>{t("projectRoles.you")}</Chip> : null}
        {account.disabled ? <Chip tone="warn">{t("projectRoles.disabled")}</Chip> : null}
        <span className="muted">{t("roleContents.count", { gains: account.gains.length, loses: account.loses.length })}</span>
      </Card.Summary>
      <Card.Body className="stack">
        <ActionNames title={t("roleContents.gains")} ids={account.gains} words={name} details={details} />
        <ActionNames title={t("roleContents.loses")} ids={account.loses} words={name} details={details} />
      </Card.Body>
    </Card>
  );
}

function Comparison({ plan, unheld, words, details }: { plan: RoleContentsPreviewResponse; unheld: number; words: Words; details: Details }) {
  const { t } = useT();
  const [all, setAll] = useState(false);
  const { accounts, unchanged } = plan;
  if (accounts === null) return <p><Chip tone="warn" className="chip-wrap">{plan.warning ?? t("roleContents.cannotCompare")}</Chip></p>;
  return (
    <>
      {accounts.length === 0 ? <p>{t(unheld === 0 ? "roleContents.noDifference" : unheld === 1 ? "roleContents.noHolder" : "roleContents.noHolders")}</p> : (all ? accounts : accounts.slice(0, FEW)).map((a) => <AccountDifference key={a.id} account={a} words={words} details={details} />)}
      {!all && accounts.length > FEW ? <div className="cluster"><Button size="sm" onClick={() => setAll(true)}>{t("roleContents.showAll", { count: accounts.length })}</Button></div> : null}
      {accounts.length > 0 && unchanged ? <p className="muted">{t(unchanged === 1 ? "roleContents.unchanged.one" : "roleContents.unchanged.other", { count: unchanged })}</p> : null}
      <ActionNames title={t("roleContents.goesOn")} ids={plan.stillHappens.map((s) => `${words(s.change)}: ${t(`roleContents.still.${s.what}`)}`)} />
    </>
  );
}

/** Does this change of the roles leave the title and the description out of both? */
function leavesTriagersOut(roles: Contents[], change: RoleContentsPreviewRequest) {
  const next = change.roles ?? {};
  if (!FOR_TRIAGERS.some((id) => Object.hasOwn(next, id))) return false;
  return FOR_TRIAGERS.every((id) => {
    const role = roles.find((r) => r.id === id);
    const actions = Object.hasOwn(next, id) ? next[id] ?? role?.standard : role?.actions;
    return actions !== undefined && !actions.includes(EDIT_TEXT);
  });
}

interface Asked { title: string; change: RoleContentsPreviewRequest }
type Ask = (title: string, change: Omit<RoleContentsPreviewRequest, "contentsRevision">) => void;

/** The server refused it because the contents were changed after the page was read. */
const isOvertaken = (e: unknown) => e instanceof ApiError && e.code === "stale" && (e.detail as { reason?: string } | null)?.reason === "contents_changed";

function ContentsDialog({ slug, asked, noTriagers, unheld, words, details, onClose, onDone }: { slug: string; asked: Asked; noTriagers: boolean; unheld: number; words: Words; details: Details; onClose: () => void; onDone: () => void }) {
  const { t } = useT();
  const { toast } = useToast();
  const line = useSentence(words);
  const titleId = useId();
  const compare = useCompareContents(slug);
  const save = useSaveContents(slug);
  const [overtaken, setOvertaken] = useState(false); /* somebody else changed the same thing: saving would undo that */
  const dialog = useCardDialog({ onClose: overtaken ? onDone : onClose, dismiss: !save.isPending, initialFocus: "dialog" });
  const [plan, setPlan] = useState<RoleContentsPreviewResponse | null>(null);
  const [refusal, setRefusal] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [accepted, setAccepted] = useState(false);
  /* A refusal is the server's own sentence; only "something changed" is ours, because the page then compares again. */
  const sentence = (e: unknown, lost: string) => (e instanceof ApiError && e.code === "stale" ? t("projectRoles.err.stale") : e instanceof ApiError && e.status >= 400 && e.status < 500 ? e.message : t(lost));
  const refused = (e: unknown, lost: string) => {
    if (!isOvertaken(e)) return setRefusal(sentence(e, lost));
    setPlan(null);
    setRefusal(null);
    setOvertaken(true);
    dialog.ref.current?.focus(); /* the button that had the focus is gone */
  };
  const load = () => {
    setPlan(null);
    setAccepted(false); /* a yes belongs to the list that was on the page */
    compare.mutate(asked.change, {
      onSuccess: setPlan,
      onError: (e) => refused(e, "roleContents.compareError"),
    });
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps -- one comparison when the dialog opens
  useEffect(load, []);
  const nobody = plan ? [...plan.nobody.actions, ...plan.nobody.transitions] : [];
  const ready = plan !== null && reason.trim() !== "" && (nobody.length === 0 || accepted) && !save.isPending;
  const run = (event: FormEvent) => {
    event.preventDefault();
    if (!ready) return;
    setRefusal(null);
    save.mutate({ ...asked.change, hash: plan.hash, reason: reason.trim(), acceptNobody: nobody.length > 0 && accepted }, {
      onSuccess: () => { toast(t("roleContents.saved")); onDone(); },
      onError: (e) => {
        refused(e, "projectRoles.err.unsure");
        if (e instanceof ApiError && e.code === "stale" && !isOvertaken(e)) {
          dialog.ref.current?.focus(); /* the button that had the focus is off while it compares again */
          load();
        }
      },
    });
  };
  return (
    <dialog {...dialog} tabIndex={-1} className="card-dialog" aria-labelledby={titleId} data-testid="contents-dialog">
      <Card as="form" onSubmit={run}>
        <Card.Header title={asked.title} titleId={titleId} />
        <Card.Body className="stack">
          {refusal ? <p role="alert">{refusal}</p> : null}
          {overtaken ? <p role="alert">{t("roleContents.overtaken")}</p> : null}
          {compare.isPending ? <p className="muted" role="status">{t("projectRoles.checking")}</p> : null}
          {plan ? (
            <>
              {!plan.inForce ? <p><Chip tone="warn" className="chip-wrap">{t(plan.inForce === null ? "projectRoles.cannotRead" : "roleContents.inactive.change")}</Chip></p> : null}
              {nobody.length > 0 ? (
                <div className="stack">
                  <ActionNames title={t("roleContents.nobodyAny")} ids={nobody} words={line} details={details} />
                  <Field control="checkbox" label={t("roleContents.acceptNobody")} checked={accepted} disabled={save.isPending} onChange={() => setAccepted(!accepted)} />
                </div>
              ) : null}
              {noTriagers ? <p><Chip tone="warn" className="chip-wrap">{t("roleContents.triagersOut")}</Chip></p> : null}
              <Comparison plan={plan} unheld={unheld} words={words} details={details} />
              <Field label={t("roleContents.reason")} hint={t("roleContents.reasonHint")} required maxLength={280} value={reason} disabled={save.isPending} onChange={(e) => setReason(e.target.value)} />
            </>
          ) : null}
        </Card.Body>
        <Card.Footer className="cluster">
          {overtaken ? <Button variant="primary" onClick={onDone}>{t("common.close")}</Button> : (
            <>
              <Button type="submit" variant="primary" disabled={!ready}>{t("roleContents.save")}</Button>
              <Button variant="ghost" disabled={save.isPending} onClick={onClose}>{t("common.cancel")}</Button>
            </>
          )}
        </Card.Footer>
      </Card>
    </dialog>
  );
}

/** The contents a role would get, as the server wants them: null is the standard. */
const wanted = (role: Contents, actions: string[]) => (same(actions, role.standard) ? null : actions);

function RoleCard({ data, role, holders, words, details, onAsk }: { data: RoleContentsResponse; role: Contents; holders: RoleAccount[] | undefined; words: Words; details: Details; onAsk: Ask }) {
  const { t } = useT();
  const basis = role.actions.join();
  const [draft, setDraft] = useDraft(role.actions, basis);
  const [chosen, setChosen] = useDraft<boolean | null>(null, basis); /* the tick for the planner, once somebody touched it */
  const [last, setLast] = useState<string | null>(null);
  const foot = useRef<HTMLDivElement>(null);
  const name = t(`accessRole.${role.id}`);
  const has = new Set(role.actions), standard = new Set(role.standard);
  const closed = !role.canChange || data.closed !== null;
  const changed = !same(draft, role.actions);
  /* Everything of a contributor is in the planner too: the two are changed together unless the admin says no. */
  const planner = role.id === "contributor" ? data.roles.find((r) => r.id === "planner" && r.canChange) : undefined;
  const plannerNext = planner && [...new Set([...planner.actions.filter((id) => !has.has(id) || draft.includes(id)), ...draft.filter((id) => !has.has(id) && planner.mayContain.includes(id))])];
  const plannerChanges = planner !== undefined && plannerNext !== undefined && changed && !same(plannerNext, planner.actions);
  /* Only taking away: the tick starts on, so it goes from both. As soon as something is added, also together with taking away, it starts off: then the change is for this role alone, unless the admin ticks it. */
  const along = plannerChanges && (chosen ?? draft.every((id) => has.has(id)));
  const ask = () => onAsk(along ? t("roleContents.dialog.both", { role: name, other: t("accessRole.planner") }) : t("roleContents.dialog.role", { role: name }), { roles: { [role.id]: wanted(role, draft), ...(along ? { planner: wanted(planner, plannerNext) } : {}) } });
  const agents = holders?.filter((a) => a.kind === "agent").length ?? 0, people = (holders?.length ?? 0) - agents;
  const count = (n: number, what: string) => (n === 0 ? "" : t(`roleContents.${what}.${n === 1 ? "one" : "other"}`, { count: n }));
  const held = [count(people, "people"), count(agents, "agents")].filter(Boolean).join(", ") || t("roleContents.heldByNobody");
  const list = (title: string, ids: string[]) => ids.length === 0 ? null : (
    <fieldset className="role-actions">
      <legend className="help-group-title">{title}</legend>
      {ids.map((id) => (
        <Fragment key={id}>
          <Field control="checkbox" label={words(id)} hint={details(id)} checked={draft.includes(id)} onChange={() => { setLast(id); setDraft(draft.includes(id) ? draft.filter((x) => x !== id) : [...draft, id]); }} />
          {last === id ? <SkipList foot={foot} /> : null}
        </Fragment>
      ))}
    </fieldset>
  );
  const inOrder = (keep: (id: string) => boolean) => data.actions.map((a) => a.id).filter(keep);
  const could = new Set(role.mayContain);
  return (
    <Card as="details" variant="accordion" data-testid={`contents-${role.id}`}>
      <Card.Summary className="contents-row" title={name}>
        <Chip tone={role.own ? "warn" : undefined}>{t(role.own ? "roleContents.own" : "roleContents.standard")}</Chip>
        {holders ? <Chip>{held}</Chip> : null}
        <span className="muted">{t(`accessRole.about.${role.id}`)}</span>
      </Card.Summary>
      <Card.Body className="stack">
        {!role.canChange ? <p>{t("roleContents.fixed")}</p> : null}
        {role.id === "triager" && data.roles.some((r) => FOR_TRIAGERS.includes(r.id) && r.actions.includes(EDIT_TEXT)) ? <p>{t("roleContents.triager")}</p> : null}
        {role.actions.length + role.locked.length === 0 ? <p>{t("roleContents.empty")}</p> : null}
        <ActionNames title={t("roleContents.added")} ids={role.actions.filter((id) => !standard.has(id))} words={words} details={details} />
        <ActionNames title={t("roleContents.left")} ids={role.standard.filter((id) => !has.has(id))} words={words} details={details} />
        {closed ? <ActionNames title={t("roleContents.may")} ids={inOrder((id) => has.has(id) || role.locked.includes(id))} words={words} details={details} /> : (
          <>
            <SkipList foot={foot} />
            {list(t("roleContents.may"), inOrder((id) => has.has(id)))}
            {list(t("roleContents.mayNot"), inOrder((id) => !has.has(id) && could.has(id)))}
            <ActionNames title={t("roleContents.always")} ids={inOrder((id) => role.locked.includes(id))} words={words} details={details} />
            {plannerChanges ? <Field control="checkbox" label={t("roleContents.along", { role: t("accessRole.planner") })} checked={along} onChange={() => setChosen(!along)} /> : null}
          </>
        )}
        {!closed || role.own ? (
          <div className="cluster" ref={foot} tabIndex={-1}>
            {!closed ? <Button variant="primary" disabled={!changed} onClick={ask}>{t("roleContents.compare")}</Button> : null}
            {!closed && changed ? <Button variant="ghost" onClick={() => setDraft(role.actions)}>{t("roleContents.reset")}</Button> : null}
            {role.own ? <Button onClick={() => onAsk(t("roleContents.dialog.back", { role: name }), { roles: { [role.id]: null } })}>{t("roleContents.back")}</Button> : null}
          </div>
        ) : null}
      </Card.Body>
    </Card>
  );
}

function StatusRules({ data, words, onAsk }: { data: RoleContentsResponse; words: Words; onAsk: Ask }) {
  const { t } = useT();
  const [draft, setDraft] = useDraft<Record<string, string>>({}, data.transitions.map((rule) => rule.needs).join());
  const needs = (rule: StatusRule) => draft[rule.id] ?? rule.needs;
  const [last, setLast] = useState<string | null>(null);
  const foot = useRef<HTMLDivElement>(null);
  const closed = data.closed !== null;
  const own = data.transitions.filter((rule) => rule.own).length;
  const stored = own > 0 || data.unknown.some((u) => u.what === "change" || u.what === "change_action");
  /* The whole table goes along: what is not named has the standard. */
  const rules = Object.fromEntries(data.transitions.filter((rule) => rule.canChange && needs(rule) !== rule.standard).map((rule) => [rule.id, needs(rule)]));
  return (
    <Card as="details" variant="accordion" data-testid="contents-status">
      <Card.Summary className="contents-row" title={t("roleContents.status.table")}>
        <Chip tone={own > 0 ? "warn" : undefined}>{own > 0 ? t(own === 1 ? "roleContents.rules.one" : "roleContents.rules.other", { count: own }) : t("roleContents.standard")}</Chip>
      </Card.Summary>
      <Card.Body className="stack">
        <p>{t("roleContents.status.ceiling")}</p>
        {closed ? null : <SkipList foot={foot} />}
        <div className="table-wrap">
          <table className="table table-stack" aria-label={t("roleContents.status.table")}>
            <thead><tr><th>{t("roleContents.colMove")}</th><th>{t("roleContents.colNeeds")}</th></tr></thead>
            <tbody>{data.transitions.map((rule) => (
              <tr key={rule.id}>
                <td data-label={t("roleContents.colMove")}>{words(rule.id)}</td>
                <td data-label={t("roleContents.colNeeds")}>
                  {!rule.canChange || closed ? <span className="cluster">{words(rule.needs)}{rule.canChange ? null : <Chip>{t("roleContents.everywhere")}</Chip>}</span> : (
                    <Field control="select" size="sm" hideLabel label={t("roleContents.needs", { move: words(rule.id) })} value={needs(rule)} onChange={(e) => { setLast(rule.id); setDraft({ ...draft, [rule.id]: e.target.value }); }}>
                      {[...new Set([rule.standard, ...data.ruleActions, NOBODY])].map((id) => <option key={id} value={id}>{id === rule.standard ? t("roleContents.isStandard", { what: words(id) }) : words(id)}</option>)}
                    </Field>
                  )}
                  {last === rule.id ? <SkipList foot={foot} /> : null}
                </td>
              </tr>
            ))}</tbody>
          </table>
        </div>
        {!closed || stored ? (
          <div className="cluster" ref={foot} tabIndex={-1}>
            {!closed ? <Button variant="primary" disabled={data.transitions.every((rule) => needs(rule) === rule.needs)} onClick={() => onAsk(t("roleContents.dialog.status"), { rules })}>{t("roleContents.compare")}</Button> : null}
            {!closed && Object.keys(draft).length > 0 ? <Button variant="ghost" onClick={() => setDraft({})}>{t("roleContents.reset")}</Button> : null}
            {stored ? <Button onClick={() => onAsk(t("roleContents.dialog.statusBack"), { rules: {} })}>{t("roleContents.back")}</Button> : null}
          </div>
        ) : null}
      </Card.Body>
    </Card>
  );
}

/** `accounts`: who has which role; absent while that is not known, or before the first version, when nobody has one. */
export function RoleContents({ slug, accounts }: { slug: string; accounts: RoleAccount[] | undefined }) {
  const { t } = useT();
  const q = useRoleContents(slug);
  const data = q.data;
  const words = useRoleWords(data);
  const known = new Map(data?.actions.map((a) => [a.id, a]));
  const details: Details = (id) => [detailOf(known.get(id)), Object.hasOwn(ALSO, id) ? t(ALSO[id]) : null].filter(Boolean).join(" ") || undefined;
  const [asked, setAsked] = useState<Asked | null>(null);
  /* After saving, the button that was pressed is off: the focus goes to the heading of its card. */
  const card = useRef<Element | null>(null);
  const [done, setDone] = useState(0);
  useEffect(() => { if (done > 0) card.current?.querySelector("summary")?.focus(); }, [done]);
  const ask: Ask = (title, change) => { card.current = document.activeElement?.closest("details") ?? null; if (data) setAsked({ title, change: { ...change, contentsRevision: data.contentsRevision } }); };
  /* A role that gives an account nothing now does not count as having it. */
  const holders = (role: string) => accounts?.filter((a) => a.roles.some((r) => r.role === role && r.counts));
  const touched = Object.keys(asked?.change.roles ?? {});
  const unheld = touched.every((role) => holders(role)?.length === 0) ? touched.length : 0;
  return (
    <>
      <Card as="section" aria-labelledby="contents-title" data-testid="role-contents">
        <Card.Header title={t("roleContents.title")} titleId="contents-title" />
        {q.isPending ? <Card.State role="status">{t("common.loading")}</Card.State> : null}
        {q.isError ? <Card.State role="alert">{t("roleContents.loadError")}</Card.State> : null}
        {data ? (
          <Card.Body className="stack">
            <p>{t("roleContents.intro")}</p>
            {!data.inForce ? <p>{t(data.inForce === null ? "projectRoles.cannotRead" : data.closed ? "roleContents.inactive.closed" : "roleContents.inactive")}</p> : null}
            {data.closed ? <p>{data.closed.replace(/[.]?$/, ".")}</p> : null}
            {data.unknown.length > 0 ? (
              <div className="stack">
                <p><Chip tone="warn" className="chip-wrap">{t("roleContents.unknown")}</Chip></p>
                <ul>{data.unknown.map((u) => (
                  <li key={`${u.what} ${u.within} ${u.name}`}>
                    {t(`roleContents.unknown.${u.what}`, { name: u.name, within: u.within === null ? "" : u.what === "role_action" ? t(`accessRole.${u.within}`) : words(u.within) })}
                    {u.what === "role" ? <> <Button size="sm" onClick={() => ask(t("roleContents.dialog.back", { role: u.name }), { roles: { [u.name]: null } })}>{t("roleContents.back")}</Button></> : null}
                  </li>
                ))}</ul>
              </div>
            ) : null}
            {data.roles.map((role) => <RoleCard key={role.id} data={data} role={role} holders={holders(role.id)} words={words} details={details} onAsk={ask} />)}
          </Card.Body>
        ) : null}
      </Card>
      {data ? (
        <Card as="section" aria-labelledby="moves-title">
          <Card.Header title={t("roleContents.status")} titleId="moves-title" />
          <Card.Body className="stack">
            <p>{t("roleContents.status.about")}</p>
            <p>{t("roleContents.status.done")}</p>
            <StatusRules data={data} words={words} onAsk={ask} />
          </Card.Body>
        </Card>
      ) : null}
      {asked ? <ContentsDialog slug={slug} asked={asked} noTriagers={data !== undefined && leavesTriagersOut(data.roles, asked.change)} unheld={unheld} words={words} details={details} onClose={() => setAsked(null)} onDone={() => { setAsked(null); setDone(done + 1); }} /> : null}
    </>
  );
}
