/* The setup box of the dashboard (CL-43 O5b, CL-265): while the wizard is open (a step pending, not put away) it is the FIRST and largest
   thing on an admin's dashboard: a Card with a title, the steps still left BY NAME (the wizard's own list: `GET /api/onboarding`, the
   same source the wizard reads) and ONE primary button, "Continue setup", which opens the first pending step. Dismiss stays, small and
   secondary. Finished or dismissed: nothing shows. An install that existed before the wizard is all skipped and shows nothing. */
import { useEffect } from "react";
import { firstPending, useDismissOnboarding, useOnboarding, wizardOpen } from "../../api/onboarding";
import { useT } from "../../i18n";
import { useToast } from "../Toast";
import { Button, Card, Chip } from "../primitives";

const LEGACY_KEY = "chl.setupNotice";

export function OnboardingNotice({ admin }: { admin: boolean }) {
  const { t } = useT();
  const onboarding = useOnboarding(admin);
  const dismiss = useDismissOnboarding();
  const { toastError } = useToast();
  useEffect(() => {
    try {
      localStorage.removeItem(LEGACY_KEY); // the flag of O2b: read once and removed, so it does not linger
    } catch {
      /* no storage: nothing to remove */
    }
  }, []);
  const data = onboarding.data;
  if (!admin || !data || !wizardOpen(data)) return null;
  const left = data.steps.filter((s) => s.state === "pending");
  const next = firstPending(data.steps);
  return (
    <Card as="section" className="setup-card" aria-labelledby="setup-notice-title" data-testid="setup-notice">
      <Card.Header title={t("dashboard.setup.title")} titleId="setup-notice-title" />
      <Card.Body>
        <p className="setup-text">{t("dashboard.setup.text", { n: left.length })}</p>
        <ol className="setup-steps" aria-label={t("dashboard.setup.left")} data-testid="setup-steps-left">
          {left.map((s) => (
            <li key={s.step}>
              <Chip>{t(`onboarding.step.${s.step}`)}</Chip>
            </li>
          ))}
        </ol>
        <div className="setup-actions">
          <Button variant="primary" to={next ? `/onboarding?step=${next}` : "/onboarding"}>{t("dashboard.setup.go")}</Button>
          <Button variant="ghost" size="sm" aria-disabled={dismiss.isPending || undefined} onClick={() => { if (!dismiss.isPending) dismiss.mutate(undefined, { onError: toastError }); }}>{t("dashboard.setup.dismiss")}</Button>
        </div>
      </Card.Body>
    </Card>
  );
}
