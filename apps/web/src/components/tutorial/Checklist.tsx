/* The tutorial checklist (CL-43 O8a, PLAN-onboarding §5): the `card-checklist` Card docked bottom right on the pages of the sample
   project, for an admin, while a run is open. The ticks come from what a person did on the sample tickets (the server derives them),
   never from a click here, so an item is not a control; the Button in the header only collapses it. Opening the sample ticket (by key or by id) ticks line 1. Not shown on any other project. */
import { useEffect, useState } from "react";
import { openRun, TUTORIAL_STEPS, useSeenTutorial, useTutorial, type TutorialRun } from "../../api/tutorial";
import { useT } from "../../i18n";
import { useTicket } from "../../api/tickets";
import { useSession } from "../../state/session";
import { Icon } from "../Icon";
import { Meter } from "../Meter";
import { Button, Card } from "../primitives";

const PHONE = "(max-width: 899px)";

/** The sample project's own pages (`/p/tutorial`) and the sample project's tickets, by the key the loaded ticket has. */
export function onSampleProject(run: TutorialRun, pathname: string, ticketKey: string | null): boolean {
  const slug = /^\/p\/([^/]+)/.exec(pathname)?.[1];
  return slug === run.projectSlug || (ticketKey !== null && ticketKey.toUpperCase().startsWith(`${run.projectKey}-`));
}

/** `/t/<ref>` is a display key (`TUT-1`) or a ticket id (`tk_…`): the checklist asks the ticket which one it is, so both forms count. */
export function Checklist({ pathname }: { pathname: string }) {
  const ref = /^\/t\/([^/]+)/.exec(pathname)?.[1];
  return ref === undefined ? <Gate pathname={pathname} ticketKey={null} /> : <TicketGate pathname={pathname} ticketRef={decodeURIComponent(ref)} />;
}

function TicketGate({ pathname, ticketRef }: { pathname: string; ticketRef: string }) {
  const { isAdmin } = useSession();
  const ticket = useTicket(ticketRef); // the page asks the same query: one request
  if (!isAdmin) return null;
  return <Gate pathname={pathname} ticketKey={ticket.data?.ticket.key ?? null} />;
}

function Gate({ pathname, ticketKey }: { pathname: string; ticketKey: string | null }) {
  const { isAdmin } = useSession();
  const relevant = /^\/(p|t)\//.test(pathname);
  const tutorial = useTutorial(isAdmin && relevant);
  const run = openRun(tutorial.data);
  if (!isAdmin || !run || !onSampleProject(run, pathname, ticketKey)) return null;
  return <ChecklistCard run={run} ticketKey={ticketKey} />;
}

function ChecklistCard({ run, ticketKey }: { run: TutorialRun; ticketKey: string | null }) {
  const { t } = useT();
  const seen = useSeenTutorial();
  const { mutate: markSeen } = seen;
  const seenDone = run.steps.find((s) => s.id === "seen")?.done ?? true;
  const onSample = run.sampleKey !== null && ticketKey?.toUpperCase() === run.sampleKey.toUpperCase();
  /* Line 1 is ticked when the sample ticket opens: one request, and only while it is not ticked. */
  useEffect(() => { if (onSample && !seenDone) markSeen(); }, [onSample, seenDone, markSeen]);
  const [collapsed, setCollapsed] = useState(() => window.matchMedia?.(PHONE).matches ?? false);
  const done = run.steps.filter((s) => s.done).length;
  const total = TUTORIAL_STEPS.length;
  const current = run.steps.find((s) => !s.done)?.id ?? null;
  const percent = Math.round((100 * done) / total);
  return (
    <Card as="aside" variant="checklist" data-collapsed={collapsed || undefined} aria-labelledby="tutorial-checklist-title" data-testid="tutorial-checklist">
      <Card.Header
        title={t("tutorial.title")}
        titleId="tutorial-checklist-title"
        headingLevel={2}
        action={
          <>
            <Meter percent={percent} label={t("tutorial.progress")} text={t("tutorial.count", { done, total })} shape="none" />
            <Button variant="ghost" size="sm" iconOnly icon={<Icon name={collapsed ? "chevron-right" : "chevron-down"} />} aria-label={t(collapsed ? "tutorial.expand" : "tutorial.collapse")} expanded={!collapsed} aria-controls="tutorial-checklist-items" onClick={() => setCollapsed((c) => !c)} />
          </>
        }
      />
      <Card.Body id="tutorial-checklist-items">
        <ul className="checklist-items">
          {run.steps.map((s) => {
            const state = s.done ? "done" : s.id === current ? "current" : "pending";
            return (
              <li key={s.id} data-state={state} data-testid={`tutorial-item-${s.id}`} aria-current={state === "current" ? "step" : undefined}>
                <Icon name={s.done ? "check" : "ring"} />
                <span>
                  <span className="sr-only">{t(s.done ? "tutorial.sr.done" : "tutorial.sr.todo")}</span>
                  {t(`tutorial.step.${s.id}`)}
                  {state === "current" ? <span className="item-hint">{t(`tutorial.hint.${s.id}`)}</span> : null}
                </span>
              </li>
            );
          })}
        </ul>
      </Card.Body>
    </Card>
  );
}
