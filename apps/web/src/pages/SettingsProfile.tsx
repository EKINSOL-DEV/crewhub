/* /settings/profile (display name), /settings/profile/appearance (theme, remembered per user) and /settings/profile/password: one page per side-menu item. */
import { useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import { useChangePassword, usePatchMe } from "../api/auth";
import { Icon } from "../components/Icon";
import { Button, Card, Field } from "../components/primitives";
import { useToast } from "../components/Toast";
import { useT } from "../i18n";
import { useSession } from "../state/session";
import { THEMES, useTheme } from "../state/theme";

const THEME_ICON = { system: "monitor", light: "sun", dark: "moon" } as const;

export function SettingsProfilePage() {
  const { t } = useT();
  const { principal, logout } = useSession();
  const { toast, toastError } = useToast();
  const patchMe = usePatchMe();
  const [name, setName] = useState(principal?.displayName ?? "");
  function saveName(e: FormEvent) {
    e.preventDefault();
    patchMe.mutate({ displayName: name.trim() }, { onSuccess: () => toast(t("common.saved")), onError: toastError });
  }
  return (
    <section className="narrow" data-testid="settings-profile">
      <Card as="form" onSubmit={saveName}>
        <Card.Header title={t("settings.profile")} />
        <Card.Body className="stack">
          <Field
            label={t("settings.displayName")}
            id="display-name"
            required
            maxLength={80}
            value={name}
            onChange={(e) => setName(e.target.value)}
            hint={t("settings.signedInAs", { id: principal?.id ?? "", role: principal?.role ? t(`role.${principal.role}`) : "" })}
          />
          <div><Button variant="primary" size="sm" type="submit" disabled={patchMe.isPending || !name.trim()}>{t("common.save")}</Button></div>
        </Card.Body>
      </Card>
      {/* CL-520: Sign out left the side menu; the same action lives here. */}
      <Card as="section" aria-labelledby="signout-title">
        <Card.Header title={t("nav.signOut")} titleId="signout-title" />
        <Card.Body className="stack">
          <div><Button size="sm" icon={<Icon name="log-out" />} data-testid="sign-out" onClick={() => void logout().catch(toastError)}>{t("nav.signOut")}</Button></div>
        </Card.Body>
      </Card>
    </section>
  );
}

export function SettingsAppearancePage() {
  const { t } = useT();
  const { theme, setTheme } = useTheme();
  return (
    <section className="narrow" data-testid="settings-appearance">
      <Card as="section" aria-labelledby="appearance-title">
        <Card.Header title={t("settings.appearance")} titleId="appearance-title" />
        <Card.Body className="stack">
          <div className="theme-options" role="group" aria-labelledby="appearance-title">
            {THEMES.map((v) => (
              <Button key={v} pressed={theme === v} className="theme-option" data-testid={`theme-${v}`} icon={<Icon name={THEME_ICON[v]} />} onClick={() => setTheme(v)}>
                {t(`theme.${v}`)}
              </Button>
            ))}
          </div>
          <p className="hint">{t("settings.appearanceHint")}</p>
        </Card.Body>
      </Card>
    </section>
  );
}

export function SettingsPasswordPage() {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const changePassword = useChangePassword();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  function savePassword(e: FormEvent) {
    e.preventDefault();
    changePassword.mutate(
      { current, new: next },
      {
        onSuccess: () => {
          setCurrent("");
          setNext("");
          toast(t("settings.passwordChanged"));
        },
        onError: (err) => (err instanceof ApiError && err.code === "bad_credentials" ? toast(t("settings.passwordWrong")) : toastError(err)),
      },
    );
  }
  return (
    <section className="narrow" data-testid="settings-password">
      <Card as="form" onSubmit={savePassword}>
        <Card.Header title={t("settings.password")} />
        <Card.Body className="stack">
          <Field label={t("settings.passwordCurrent")} id="pw-current" type="password" autoComplete="current-password" required maxLength={256} value={current} onChange={(e) => setCurrent(e.target.value)} />
          <Field label={t("settings.passwordNew")} id="pw-new" type="password" autoComplete="new-password" required minLength={8} maxLength={256} value={next} onChange={(e) => setNext(e.target.value)} hint={t("settings.passwordHint")} />
          <div><Button variant="primary" size="sm" type="submit" disabled={changePassword.isPending}>{t("settings.passwordChange")}</Button></div>
        </Card.Body>
      </Card>
    </section>
  );
}
