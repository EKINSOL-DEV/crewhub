/* The Ready for deploy column's own parts (CL-128): its header with the owner's "Deploy…" menu item and the confirmation Card, and the
   deploy panel above the board. Only primitives (Button, Card, Chip, Menu) and variants of them. The OWNER presses Deploy; the server
   pins the sha, the operator agent deploys it, and the panel shows the request until the person hides it. */
import { useEffect, useRef, useState } from "react";
import { ApiError } from "../../api/client";
import type { Deploy, TicketCard } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Icon } from "../Icon";
import { Button, Card, Chip, Field, Menu, type MenuItem } from "../primitives";
import { useToast } from "../Toast";
import { isOpen, leaseExpired, phraseOk, useCancelDeploy, useForceRelease, useLatestDeploy, usePressDeploy } from "../../api/deploys";
import { useHasReleaseRepo } from "./queries";
import "./deploy.css";
import { formatMoment } from "../../lib/time";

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

function DeployConfirm({ slug, cards, onClose }: { slug: string; cards: TicketCard[]; onClose: () => void }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const press = usePressDeploy(slug);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []); /* the confirmation opens: the focus goes into it, to its title */
  const run = () =>
    press.mutate(undefined, {
      onSuccess: () => {
        toast(t("deploy.confirm.requested"), t("deploy.confirm.requestedText"));
        onClose();
      },
      onError: (e) => {
        toastError(e);
        if (e instanceof ApiError && e.status === 409) onClose();
      },
    });
  return (
    <Card as="section" className="deploy-confirm" aria-label={cards.length === 1 ? t("deploy.confirm.titleOne") : t("deploy.confirm.title", { n: cards.length })} data-testid="deploy-confirm">
      <Card.Body>
        <Card.Title level={3} ref={heading} tabIndex={-1}>{cards.length === 1 ? t("deploy.confirm.titleOne") : t("deploy.confirm.title", { n: cards.length })}</Card.Title>
        <p className="subtle">{t("deploy.confirm.text")}</p>
        <p className="deploy-label">{t("deploy.confirm.tickets")}</p>
        <ul className="deploy-tickets">
          {cards.map((c) => (
            <li key={c.id}>
              <span className="cell-mono">{c.key}</span> {c.title}
            </li>
          ))}
        </ul>
        <div className="deploy-actions">
          <Button variant="primary" disabled={press.isPending} data-testid="deploy-confirm-submit" onClick={run}>{t("deploy.confirm.submit")}</Button>
          <Button variant="ghost" disabled={press.isPending} data-testid="deploy-confirm-cancel" onClick={onClose}>{t("deploy.confirm.cancel")}</Button>
        </div>
      </Card.Body>
    </Card>
  );
}

/* The column header: status icon, title, count and the three-dots menu. For the owner the menu starts with "Deploy…" (with the reason
   as its hint, and a reason chip under the header, when it cannot be pressed). The confirmation is a Card under the header. */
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
      {asking && isOwner && cards.length > 0 ? <DeployConfirm slug={slug} cards={cards} onClose={() => setAsking(false)} /> : null}
    </>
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
