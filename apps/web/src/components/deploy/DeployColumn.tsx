/* The Ready for deploy column's own parts (CL-128): its header with the owner's "Deploy…" menu item and the confirmation Card, and the
   deploy panel above the board. Only primitives (Button, Card, Chip, Menu) and variants of them. The OWNER presses Deploy; the server
   pins the sha, the operator agent deploys it, and the panel shows the request until the person hides it. */
import { useEffect, useId, useRef, useState } from "react";
import { ApiError } from "../../api/client";
import type { Deploy, DeployChangeStep, DeployNext, TicketCard } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Icon } from "../Icon";
import { Button, Card, Chip, Field, Menu, type MenuItem } from "../primitives";
import { useCardDialog } from "../primitives/useCardDialog";
import { useToast } from "../Toast";
import { isOpen, leaseExpired, phraseOk, useCancelDeploy, useForceRelease, useLatestDeploy, useNextDeploy, usePressDeploy } from "../../api/deploys";
import { useHasReleaseRepo } from "./queries";
import "./deploy.css";
import { formatMoment, formatMomentSentence } from "../../lib/time";

type Translate = (key: string, vars?: Record<string, string | number>) => string;

/* The state chip's text and its Chip.Check state (a spinner while the request waits or runs). Literal keys, no template. */
export function stateOf(t: Translate, d: Deploy): { text: string; check: "checking" | "ok" | "missing" | "unknown" } {
  switch (d.state) {
    case "requested": return { text: t("deploy.state.requested"), check: "checking" };
    case "cancelling": return { text: t("deploy.state.cancelling"), check: "checking" };
    case "running": return d.outcome === "check_ok" ? { text: t("deploy.state.gate"), check: "checking" } : { text: t("deploy.state.running"), check: "checking" };
    case "done": return { text: t("deploy.state.done"), check: "ok" };
    case "failed": return { text: t("deploy.state.failed"), check: "missing" };
    case "refused": return { text: t("deploy.state.refused"), check: "missing" };
    default: return { text: t("deploy.state.cancelled"), check: "unknown" };
  }
}

function outcomeText(t: Translate, d: Deploy): string | null {
  switch (d.outcome) {
    case "check_ok": return t("deploy.outcome.check_ok");
    case "check_red": return t("deploy.outcome.check_red");
    case "drain": return t("deploy.outcome.drain");
    case "deploy_failed": return t("deploy.outcome.deploy_failed");
    case "smoke_failed": return t("deploy.outcome.smoke_failed");
    case "sha_mismatch": return t("deploy.outcome.sha_mismatch");
    case "cancelled": return t("deploy.outcome.cancelled");
    case "deploy_in_progress_on_host": return t("deploy.outcome.deploy_in_progress_on_host");
    case "released": return t("deploy.outcome.released");
    case "other": return t("deploy.outcome.other");
    default: return null;
  }
}

/* Why Deploy cannot be pressed now, or null. Pure, so it is unit-tested. */
export function deployBlock(t: Translate, v: { open: boolean; count: number; hasRepo: boolean | undefined }): string | null {
  if (v.open) return t("deploy.disabled.open");
  if (v.hasRepo === false) return t("deploy.disabled.noRepo");
  if (v.count === 0) return t("deploy.disabled.empty");
  return null;
}

function sentenceOf(t: Translate, e: unknown): string {
  const key = e instanceof ApiError ? `error.${e.code}` : "";
  const known = key ? t(key) : key;
  return known !== key ? known : e instanceof Error ? e.message : t("common.error");
}

/* The refusals after which the window stays open and reads again: what it showed is not what is there now. */
const MOVED = ["head_moved", "target_changed", "tickets_changed"];
type Refused = { code: string; shown: DeployNext };
const idsOf = (n: DeployNext) => n.tickets.map((x) => x.ticketId).sort().join();

/* What changed since the refused press: one note for the commit, one for the tickets. The server names only the first difference it meets, so what was shown
   is also compared with what is read after it (`now`). */
function changedSince({ code, shown }: Refused, now: DeployNext | undefined): { commit: string | null; tickets: boolean } {
  const target = code === "target_changed" || (now !== undefined && (now.repo !== shown.repo || now.branch !== shown.branch));
  const head = code === "head_moved" || (now?.commit != null && now.commit.sha !== shown.commit?.sha);
  return { commit: target ? "deploy.confirm.target" : head ? "deploy.confirm.moved" : null, tickets: code === "tickets_changed" || (now !== undefined && idsOf(now) !== idsOf(shown)) };
}

/* What goes live (CL-947): the repository, the branch and the commit; or that it is being read, or that GitHub gave no answer. The title is a text from
   outside: plain text, on its own line, never a heading. */
function WhatGoesLive({ next, reading, error, onAgain }: { next: DeployNext | undefined; reading: boolean; error: string | null; onAgain: () => void }) {
  const { t } = useT();
  if (reading) return <p className="subtle deploy-line" role="status">{t("deploy.confirm.reading")}</p>;
  const problem = error ?? (next?.commit ? null : t("deploy.confirm.noCommit"));
  return (
    <div className="deploy-seen">
      {next ? <p className="subtle deploy-line" data-testid="deploy-next-branch">{t("deploy.panel.repo", { repo: next.repo, branch: next.branch })}</p> : null}
      {next?.commit && !problem ? (
        <p className="deploy-line" data-testid="deploy-next-commit">
          <code className="cell-mono" title={next.commit.sha}>{next.commit.sha.slice(0, 12)}</code> {next.commit.title || t("deploy.confirm.noTitle")}
        </p>
      ) : null}
      {problem ? (
        <>
          <Chip tone="warn" className="chip-wrap" role="alert" data-testid="deploy-next-problem">{problem}</Chip>
          <Button size="sm" data-testid="deploy-next-again" onClick={onAgain}>{t("deploy.confirm.again")}</Button>
        </>
      ) : null}
    </div>
  );
}

function stepText(t: Translate, s: DeployChangeStep): string {
  const by = s.by?.displayName ?? t("deploy.confirm.changed.someone");
  const who = s.onBehalfOf ? t("deploy.confirm.changed.behalf", { who: by, owner: s.onBehalfOf.displayName }) : by;
  const when = formatMomentSentence(t, s.at);
  return s.kind === "branch" ? t("deploy.confirm.changed.branch", { before: s.before ?? "", after: s.after, who, when }) : t("deploy.confirm.changed.repo", { after: s.after, who, when });
}

/* Next to the last time that something went live (CL-947): another repository or branch (from what to what, by whom, when), and the same or an older commit. */
function SinceLast({ next }: { next: DeployNext }) {
  const { t } = useT();
  const { change } = next;
  return (
    <div className="deploy-seen" data-testid="deploy-since-last">
      {next.first ? <p className="subtle deploy-line">{t("deploy.confirm.first")}</p> : null}
      {next.age === "same" ? <p className="subtle deploy-line">{t("deploy.confirm.same")}</p> : null}
      {next.age === "older" ? <Chip tone="warn" className="chip-wrap">{t("deploy.confirm.older")}</Chip> : null}
      {change ? (
        <>
          <Chip tone="warn" className="chip-wrap">{t("deploy.confirm.changed", { fromRepo: change.fromRepo, fromBranch: change.fromBranch, repo: next.repo, branch: next.branch })}</Chip>
          {change.steps.length === 0 ? <p className="subtle deploy-line">{t("deploy.confirm.changed.unknown")}</p> : null}
          <ul className="deploy-tickets">
            {change.steps.map((s) => <li key={`${s.at} ${s.kind}`} className="subtle deploy-line">{stepText(t, s)}</li>)}
          </ul>
        </>
      ) : null}
    </div>
  );
}

export function DeployConfirm({ slug, onClose }: { slug: string; onClose: () => void }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const press = usePressDeploy(slug);
  const read = useNextDeploy(slug);
  const reading = read.isFetching;
  const next = read.isError ? undefined : read.data;
  const tickets = reading ? [] : (next?.tickets ?? []); /* the server's own list, never the board's: it is what the press is compared with */
  const title = tickets.length === 0 ? t("deploy.confirm.titleNone") : tickets.length === 1 ? t("deploy.confirm.titleOne") : t("deploy.confirm.title", { n: tickets.length });
  const [refused, setRefused] = useState<Refused | null>(null);
  const changed = refused ? changedSince(refused, reading ? undefined : next) : null;
  const titleId = useId();
  const dialog = useCardDialog({ onClose, dismiss: !press.isPending, initialFocus: "dialog" }); /* the focus goes to the window, never to its button */
  const run = () => {
    if (!next?.commit || reading) return;
    setRefused(null);
    press.mutate({ repo: next.repo, branch: next.branch, sha: next.commit.sha, tickets: next.tickets.map((x) => x.ticketId) }, {
      onSuccess: () => {
        toast(t("deploy.confirm.requested"), t("deploy.confirm.requestedText"));
        onClose();
      },
      onError: (e) => {
        if (e instanceof ApiError && MOVED.includes(e.code)) { /* stays open: it shows what is there now, and the owner presses again */
          setRefused({ code: e.code, shown: next });
          dialog.ref.current?.focus(); /* the button that had the focus is off while the new commit is read */
          void read.refetch();
          return;
        }
        toastError(e);
        if (e instanceof ApiError && e.status === 409) onClose();
      },
    });
  };
  return (
    <dialog {...dialog} tabIndex={-1} className="card-dialog" aria-labelledby={titleId} data-testid="deploy-confirm">
      <Card>
      <Card.Header title={title} titleId={titleId} />
      <Card.Body>
        <p className="subtle">{t("deploy.confirm.text")}</p>
        <p className="deploy-label">{t("deploy.confirm.commit")}</p>
        {changed?.commit ? <Chip tone="warn" className="chip-wrap" role="alert" data-testid="deploy-moved-on">{t(changed.commit)}</Chip> : null}
        <WhatGoesLive next={next} reading={reading} error={read.isError ? sentenceOf(t, read.error) : null} onAgain={() => void read.refetch()} />
        {next && !reading ? <SinceLast next={next} /> : null}
        {tickets.length > 0 || changed?.tickets ? (
          <>
            <p className="deploy-label">{t("deploy.confirm.tickets")}</p>
            {changed?.tickets ? <Chip tone="warn" className="chip-wrap" role="alert" data-testid="deploy-tickets-moved">{t("deploy.confirm.ticketsMoved")}</Chip> : null}
            <ul className="deploy-tickets" data-testid="deploy-confirm-tickets">
              {tickets.map((x) => <li key={x.ticketId}><span className="cell-mono">{x.key}</span> {x.title}</li>)}
            </ul>
          </>
        ) : null}
      </Card.Body>
      <Card.Footer className="cluster">
        <Button variant="primary" disabled={press.isPending || reading || !next?.commit} data-testid="deploy-confirm-submit" onClick={run}>{t("deploy.confirm.submit")}</Button>
        <Button variant="ghost" disabled={press.isPending} data-testid="deploy-confirm-cancel" onClick={onClose}>{t("deploy.confirm.cancel")}</Button>
      </Card.Footer>
      </Card>
    </dialog>
  );
}

/* The column header: status icon, title, count and the three-dots menu. For the owner the menu starts with "Deploy…" (with the reason
   as its hint, and a reason chip under the header, when it cannot be pressed). The confirmation is a dialog Card: what it says scrolls, its two buttons stay in view. */
export function ReadyHeader({ slug, label, cards, foldItems }: { slug: string; label: string; cards: TicketCard[]; foldItems: MenuItem[] }) {
  const { t } = useT();
  const { isOwner } = useSession();
  const latest = useLatestDeploy(slug, true).data;
  const hasRepo = useHasReleaseRepo(slug, true);
  const [asking, setAsking] = useState(false);
  const header = useRef<HTMLElement>(null);
  const wasAsking = useRef(false);
  /* The confirmation closes (Deploy, Cancel or a 409): the focus goes back to the column's three-dots button that opened it. */
  useEffect(() => {
    if (wasAsking.current && !asking) header.current?.querySelector<HTMLButtonElement>("button[aria-haspopup]")?.focus();
    wasAsking.current = asking;
  }, [asking]);
  const block = deployBlock(t, { open: isOpen(latest), count: cards.length, hasRepo });
  const items: MenuItem[] = [
    ...(isOwner ? [{ label: t("deploy.menu.deploy"), hint: block ?? undefined, disabled: block !== null, onSelect: () => setAsking(true) } as MenuItem, { separator: true } as MenuItem] : []),
    ...foldItems,
  ];
  return (
    <>
      <header ref={header} className="column-header">
        <Chip.Status value="in_progress" iconOnly decorative />
        <h2 id="col-ready_for_deploy" className="column-title" tabIndex={-1}>{label}</h2>
        <span className="badge" aria-label={t("board.columnLabel", { status: label, count: cards.length })}>{cards.length}</span>
        <Menu
          trigger="more"
          name={t("board.ready.menu")}
          items={items}
        />
      </header>
      {isOwner && block && cards.length > 0 ? (
        <p className="deploy-reason">
          <Chip tone="warn" data-testid="deploy-reason">{block}</Chip>
        </p>
      ) : null}
      {asking && isOwner && cards.length > 0 ? <DeployConfirm slug={slug} onClose={() => setAsking(false)} /> : null}
    </>
  );
}

/* The same on the phone's board, where a status has no menu: a button above the rows, and the reason when it cannot be pressed. */
export function ReadyPutLive({ slug, count }: { slug: string; count: number }) {
  const { t } = useT();
  const { isOwner } = useSession();
  const latest = useLatestDeploy(slug, true).data;
  const hasRepo = useHasReleaseRepo(slug, true);
  const [asking, setAsking] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  if (!isOwner) return null;
  const block = deployBlock(t, { open: isOpen(latest), count, hasRepo });
  return (
    <div className="deploy-actions deploy-phone">
      <Button ref={button} variant="primary" disabled={block !== null} data-testid="deploy-open" onClick={() => setAsking(true)}>{t("deploy.menu.deploy")}</Button>
      {block ? <Chip tone="warn" className="chip-wrap" data-testid="deploy-reason">{block}</Chip> : null}
      {asking ? <DeployConfirm slug={slug} onClose={() => { setAsking(false); button.current?.focus(); }} /> : null}
    </div>
  );
}

/* The owner's way out when the operator went silent past its lease (never offered before): freeing the slot does not stop a deploy that may
   still be running, so the risk is said and the sentence is typed. */
function ReleaseSlot({ deploy, slug }: { deploy: Deploy; slug: string }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const release = useForceRelease(slug);
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const when = deploy.leaseExpiresAt ? formatMoment(deploy.leaseExpiresAt) : "";
  const run = () =>
    release.mutate(
      { deploy, confirm: typed },
      {
        onSuccess: () => {
          setOpen(false);
          setTyped("");
          toast(t("deploy.release.done"));
        },
        onError: toastError,
      },
    );
  return (
    <div className="deploy-sure" data-testid="deploy-silent">
      <p className="subtle">{t("deploy.silent", { when })}</p>
      {open ? (
        <div role="group" aria-label={t("deploy.release.title")} data-testid="deploy-release-form">
          <p className="subtle">{t("deploy.release.risk")}</p>
          <Field label={t("deploy.release.field")} value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" data-testid="deploy-release-field" />
          <div className="deploy-actions">
            <Button size="sm" variant="danger" disabled={!phraseOk(typed) || release.isPending} data-testid="deploy-release-submit" onClick={run}>{t("deploy.release.submit")}</Button>
            <Button size="sm" variant="ghost" data-testid="deploy-release-keep" onClick={() => { setOpen(false); setTyped(""); }}>{t("deploy.release.keep")}</Button>
          </div>
        </div>
      ) : (
        <Button size="sm" variant="danger" data-testid="deploy-release-open" onClick={() => setOpen(true)}>{t("deploy.release.open")}</Button>
      )}
    </div>
  );
}

/* The latest deploy request of the project above the board: state chip, the pinned commit, the tickets, the operator's report. */
export function DeployPanel({ slug }: { slug: string }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const { isOwner } = useSession();
  const latest = useLatestDeploy(slug, true).data;
  const cancel = useCancelDeploy(slug);
  const [hidden, setHidden] = useState<string | null>(null);
  const [sure, setSure] = useState(false);
  const [, tick] = useState(0);
  const shown = latest && (isOpen(latest) || hidden !== latest.id) ? latest : null;
  /* The lease runs out while the page is open: draw again then, so the way out appears without a reload. */
  const lease = shown?.leaseExpiresAt ?? null;
  useEffect(() => {
    if (!lease) return;
    const wait = Date.parse(lease) - Date.now();
    if (wait <= 0) return;
    const id = setTimeout(() => tick((n) => n + 1), Math.min(wait + 500, 2_000_000_000));
    return () => clearTimeout(id);
  }, [lease]);
  /* The live region is part of the board from the start (a region that appears together with its text is not announced) and says each
     new state of the request. */
  const live = (
    <div className="sr-only" role="status" aria-live="polite" data-testid="deploy-live">
      {shown ? t("deploy.live", { state: stateOf(t, shown).text }) : ""}
    </div>
  );
  if (!shown) return live;
  const st = stateOf(t, shown);
  const outcome = outcomeText(t, shown);
  const copy = () => {
    void navigator.clipboard?.writeText(shown.sha).then(() => toast(t("deploy.panel.copied")), () => undefined);
  };
  const doCancel = () =>
    cancel.mutate(shown, {
      onSuccess: ({ deploy }) => {
        setSure(false);
        toast(t(deploy.state === "cancelling" ? "deploy.panel.cancelling" : "deploy.panel.cancelled"));
      },
      onError: (e) => {
        setSure(false);
        toastError(e);
      },
    });
  return (
    <>
      {live}
      <Card as="section" className="deploy-panel" aria-label={t("deploy.panel.label")} data-testid="deploy-panel" data-state={shown.state}>
        <Card.Header
          title={t("deploy.panel.title")}
          titleId="deploy-panel-title"
          headingLevel={3}
          action={<Chip.Check state={st.check}>{st.text}</Chip.Check>}
        />
        <Card.Body>
          <p className="deploy-line">
            <span className="deploy-label">{t("deploy.panel.sha")}</span>{" "}
            <code className="cell-mono" title={shown.sha} data-testid="deploy-sha">{shown.sha.slice(0, 12)}</code>{" "}
            <Button size="sm" variant="ghost" iconOnly icon={<Icon name="copy" size="sm" />} aria-label={t("deploy.panel.copy")} onClick={copy} />{" "}
            <span className="subtle">{t("deploy.panel.repo", { repo: shown.repo, branch: shown.branch })}</span>
          </p>
          <p className="subtle deploy-line">
            {t("deploy.panel.requestedBy", { who: shown.requestedBy.displayName })}
            {shown.claimedBy ? ` · ${t("deploy.panel.claimedBy", { who: shown.claimedBy.displayName })}` : ""}
            {outcome ? ` · ${outcome}` : ""}
          </p>
          {shown.report ? (
            <>
              <p className="deploy-label">{t("deploy.panel.report")}</p>
              <p data-testid="deploy-report">{shown.report}</p>
            </>
          ) : null}
          {shown.failing.length > 0 ? (
            <>
              <p className="deploy-label">{t("deploy.panel.failing")}</p>
              <ul className="deploy-failing" data-testid="deploy-failing">
                {shown.failing.map((name) => <li key={name} className="cell-mono">{name}</li>)}
              </ul>
            </>
          ) : null}
          <p className="deploy-label">{t("deploy.panel.tickets", { n: shown.tickets.length })}</p>
          <ul className="deploy-tickets">
            {shown.tickets.map((x) => (
              <li key={x.ticketId}>
                <Chip.Link type="ticket" to={`/t/${x.key}`} linkKey={x.key} title={x.title} hint={t("deploy.panel.ticketLink", { key: x.key })} />
              </li>
            ))}
          </ul>
          {shown.passed !== null || shown.failed !== null ? <p className="subtle" data-testid="deploy-counts">{t("deploy.panel.counts", { passed: shown.passed ?? 0, failed: shown.failed ?? 0 })}</p> : null}
          {shown.moved !== null ? <p className="subtle" data-testid="deploy-moved">{t("deploy.panel.moved", { moved: shown.moved, skipped: shown.skipped ?? 0 })}</p> : null}
          {isOwner && leaseExpired(shown) ? <ReleaseSlot deploy={shown} slug={slug} /> : null}
          {sure ? (
            <div className="deploy-sure" role="group" aria-label={t("deploy.panel.cancelConfirm")} data-testid="deploy-cancel-sure">
              <p className="subtle">{t("deploy.panel.cancelRunning")}</p>
              <div className="deploy-actions">
                <Button size="sm" variant="danger" disabled={cancel.isPending} data-testid="deploy-cancel-yes" onClick={doCancel}>{t("deploy.panel.cancelConfirm")}</Button>
                <Button size="sm" variant="ghost" disabled={cancel.isPending} data-testid="deploy-cancel-keep" onClick={() => setSure(false)}>{t("deploy.panel.cancelKeep")}</Button>
              </div>
            </div>
          ) : (
            <div className="deploy-actions">
              {isOwner && shown.state === "cancelling" ? <p className="subtle" data-testid="deploy-cancelling-note">{t("deploy.panel.cancellingNote")}</p> : null}
              {isOwner && isOpen(shown) && shown.state !== "cancelling" ? (
                <Button size="sm" disabled={cancel.isPending} data-testid="deploy-cancel" onClick={() => (shown.state === "running" ? setSure(true) : doCancel())}>
                  {t("deploy.panel.cancel")}
                </Button>
              ) : null}
              {!isOpen(shown) ? <Button size="sm" variant="ghost" data-testid="deploy-hide" onClick={() => setHidden(shown.id)}>{t("deploy.panel.hide")}</Button> : null}
            </div>
          )}
        </Card.Body>
      </Card>
    </>
  );
}
