/* The wizard's last step (CL-43 O8b, PLAN-onboarding §2.3 step 6): the Inbox, where it is and who leads it, one sentence on the Quick ask,
   and then Finish (the frame's Continue on the last step marks the step done; the server writes `onboarding_completed_at` once no step is
   pending). Read-only: the only request of its own is the project list. */
import { useProjects } from "../../api/projects";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Button, Chip } from "../primitives";
import type { StepBodyProps } from "./steps";

export const INBOX_SLUG = "inbox";

export function InboxStep(_props: StepBodyProps) {
  const { t } = useT();
  const projects = useProjects(true);
  const inbox = projects.data?.projects.find((p) => p.slug === INBOX_SLUG && !p.archivedAt);
  return (
    <div className="wizard-group" data-testid="step-body-inbox">
      <p className="wizard-lead">{t("onboarding.inbox.text")}</p>
      {projects.isError ? (
        <p role="alert">{t("onboarding.inbox.loadError")}</p>
      ) : !projects.data ? (
        <p role="status">{t("common.loading")}</p>
      ) : inbox ? (
        <dl className="wizard-facts" data-testid="inbox-facts">
          <div><dt>{t("onboarding.inbox.board")}</dt><dd>{inbox.name} <Chip>{inbox.key}</Chip></dd></div>
          <div><dt>{t("onboarding.inbox.lead")}</dt><dd><Chip.Person person={{ kind: inbox.lead.kind, displayName: inbox.lead.displayName }}>{inbox.lead.displayName}</Chip.Person></dd></div>
        </dl>
      ) : (
        <p className="subtle" data-testid="inbox-missing">{t("onboarding.inbox.missing")}</p>
      )}
      <p className="wizard-lead">{t("onboarding.inbox.quickAsk")}</p>
      {inbox ? <div><Button to={`/p/${INBOX_SLUG}`} icon={<Icon name="arrow-right" size="sm" />}>{t("onboarding.inbox.open")}</Button></div> : null}
      <p className="wizard-lead">{t("onboarding.inbox.finish")}</p>
    </div>
  );
}
