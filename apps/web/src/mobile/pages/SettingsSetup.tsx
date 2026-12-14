/* Setup on a phone (CL-474 slice 8d): the table of the wizard's steps becomes one row per step (`step · state · when, by whom`) and a tap opens that step of the wizard (the
   same link as the desktop's Open). Restart keeps its confirmation, below the list, with the sentence that it changes no data. Admin only, as on the desktop. */
import { Link, useNavigate } from "react-router-dom";
import { STEP_NAMES, useOnboarding, useRestartOnboarding } from "../../api/onboarding";
import { LoadError } from "../../components/LoadError";
import { Icon } from "../../components/Icon";
import { Button } from "../../components/primitives";
import AdminOnly from "../../components/settings/AdminOnly";
import { ConfirmRow, useConfirm } from "../../components/settings/confirm";
import { usePrincipals } from "../../api/principals";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import "../phone.css";
import "./settings-phone.css";
import { formatAgo } from "../../lib/time";

export default function SettingsSetupPhone() {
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
      <div className="phone-page" data-testid="settings-setup">
        <p className="subtle settings-intro">{t("settingsSetup.intro")}</p>
        {data ? null : <LoadError query={onboarding} what={t("settingsSetup.loadError")} />}
        {!data && !onboarding.isError ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
        {data ? (
          <>
            <p className="subtle settings-intro" data-testid="setup-status" role="status">
              {data.completedAt ? t("settingsSetup.completed", { age: formatAgo(t, data.completedAt, { sentence: true }) }) : t("settingsSetup.notCompleted")}
            </p>
            <ul className="phone-list">
              {STEP_NAMES.map((name) => {
                const step = byName.get(name);
                const meta = step ? [t(`settingsSetup.state.${step.state}`), t("settingsSetup.changed", { age: formatAgo(t, step.updatedAt), who: nameOf(step.updatedBy) })].join(" · ") : "";
                return (
                  <li key={name} data-testid={`setup-row-${name}`} data-state={step?.state}>
                    <Link className="row-stack row-stack-plain" to={`/onboarding?step=${name}`}>
                      <span className="row-stack-title">{t(`onboarding.step.${name}`)}</span>
                      <span className="row-stack-meta">{meta}</span>
                      <span className="trail"><Icon name="chevron-right" /></span>
                    </Link>
                  </li>
                );
              })}
            </ul>
            <div className="settings-toolbar">
              {confirm.open ? (
                <ConfirmRow confirm={confirm} question={t("settingsSetup.restart.confirm")} disabled={restart.isPending} onConfirm={() => restart.mutate(undefined, { onSuccess: () => navigate("/onboarding") })} />
              ) : (
                <Button ref={confirm.trigger} disabled={restart.isPending} onClick={confirm.ask}>{restart.isPending ? t("settingsSetup.restarting") : t("settingsSetup.restart")}</Button>
              )}
            </div>
            {restart.isError ? <p className="phone-empty" role="alert" data-testid="setup-restart-error">{t("settingsSetup.restartError")}</p> : null}
            <p className="subtle settings-intro">{t("settingsSetup.restart.note")}</p>
          </>
        ) : null}
      </div>
    </AdminOnly>
  );
}
