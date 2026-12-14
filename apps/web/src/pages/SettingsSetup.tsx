/* /settings/setup (admin): the wizard's steps after the first run (CL-43 O8b, PLAN-onboarding §2.2). One row per step with its state, when it
   last changed and who changed it; Open goes to that step of the wizard. Restart puts every step back to pending and opens the wizard: it
   changes no data (the server touches only the step rows and its two onboarding keys), and the page says so. */
import { useNavigate } from "react-router-dom";
import { usePrincipals } from "../api/principals";
import { STEP_NAMES, useOnboarding, useRestartOnboarding } from "../api/onboarding";
import { Icon } from "../components/Icon";
import { Button, Card, Chip } from "../components/primitives";
import AdminOnly from "../components/settings/AdminOnly";
import { ConfirmRow, useConfirm } from "../components/settings/confirm";
import "../components/settings/table.css";
import { LoadError } from "../components/LoadError";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import SettingsSetupPhone from "../mobile/pages/SettingsSetup";
import { useSession } from "../state/session";
import { formatAgo } from "../lib/time";

/* CL-474: the phone view is src/mobile/pages/SettingsSetup.tsx (rows, not a table); the desktop page below is unchanged. */
export default function SettingsSetupPage() {
  return usePageLayout() ? <SettingsSetupPhone /> : <DesktopSettingsSetupPage />;
}

function DesktopSettingsSetupPage() {
  const { t } = useT();
  const { isAdmin } = useSession();
  const navigate = useNavigate();
  const onboarding = useOnboarding(isAdmin);
  const restart = useRestartOnboarding();
  const confirm = useConfirm();
  const principals = usePrincipals();
  const nameOf = (id: string) => principals.data?.principals.find((p) => p.id === id)?.displayName ?? id;
  const data = onboarding.data;
  const byName = new Map((data?.steps ?? []).map((s) => [s.step, s]));
  return (
    <AdminOnly>
      <section className="stack" data-testid="settings-setup" aria-label={t("settingsSetup.page")}>
        <p className="subtle">{t("settingsSetup.intro")}</p>
        {onboarding.isError && !data ? (
          <LoadError query={onboarding} what={t("settingsSetup.loadError")} />
        ) : !data ? (
          <p role="status">{t("common.loading")}</p>
        ) : (
          <Card as="section" aria-labelledby="setup-title">
            <Card.Header
              title={t("settingsSetup.title")}
              titleId="setup-title"
              action={
                confirm.open ? (
                  <ConfirmRow confirm={confirm} question={t("settingsSetup.restart.confirm")} disabled={restart.isPending} onConfirm={() => restart.mutate(undefined, { onSuccess: () => navigate("/onboarding") })} />
                ) : (
                  <Button size="sm" ref={confirm.trigger} disabled={restart.isPending} onClick={confirm.ask}>
                    {restart.isPending ? t("settingsSetup.restarting") : t("settingsSetup.restart")}
                  </Button>
                )
              }
            />
            <Card.Body>
              <p className="subtle" data-testid="setup-status" role="status">
                {data.completedAt ? t("settingsSetup.completed", { age: formatAgo(t, data.completedAt, { sentence: true }) }) : t("settingsSetup.notCompleted")}
              </p>
              {restart.isError ? <p role="alert" data-testid="setup-restart-error">{t("settingsSetup.restartError")}</p> : null}
            </Card.Body>
            <div className="table-wrap">
              <table className="table" aria-label={t("settingsSetup.title")}>
                <thead>
                  <tr>
                    <th>{t("settingsSetup.col.step")}</th>
                    <th>{t("settingsSetup.col.state")}</th>
                    <th className="col-hide-narrow">{t("settingsSetup.col.changed")}</th>
                    <th><span className="sr-only">{t("settingsSetup.col.actions")}</span></th>
                  </tr>
                </thead>
                <tbody>
                  {STEP_NAMES.map((name, i) => {
                    const step = byName.get(name);
                    return (
                      <tr key={name} data-testid={`setup-row-${name}`} data-state={step?.state}>
                        <td><Chip.Step state={step?.state ?? "pending"} number={i + 1}>{t(`onboarding.step.${name}`)}</Chip.Step></td>
                        <td>{step ? t(`settingsSetup.state.${step.state}`) : ""}</td>
                        <td className="col-hide-narrow subtle">{step ? t("settingsSetup.changed", { age: formatAgo(t, step.updatedAt), who: nameOf(step.updatedBy) }) : ""}</td>
                        <td>
                          <Button size="sm" to={`/onboarding?step=${name}`} icon={<Icon name="arrow-right" size="sm" />}>
                            {t("settingsSetup.open")}<span className="sr-only"> {t(`onboarding.step.${name}`)}</span>
                          </Button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <Card.Body><p className="subtle">{t("settingsSetup.restart.note")}</p></Card.Body>
          </Card>
        )}
      </section>
    </AdminOnly>
  );
}
