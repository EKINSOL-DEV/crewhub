/* /login: id + password against POST /api/auth/login, then back to where the visitor came from. While setup is still open (no
   account exists yet) it hands over to /setup instead. */
import { useState, type FormEvent } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { ApiError } from "../api/client";
import { useT } from "../i18n";
import { useSetupStatus } from "../api/setup";
import { useBrand } from "../state/brand";
import { useSession } from "../state/session";

export default function LoginPage() {
  const { t } = useT();
  const { subtitle, markStyle } = useBrand();
  const { status, login, signOutNotSaved } = useSession();
  const location = useLocation();
  const [id, setId] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const setup = useSetupStatus(); // a fresh install has no account to sign in with: it goes to /setup (a failed answer is ignored)

  const from = (location.state as { from?: string } | null)?.from;
  /* Only an in-app path: "/x" yes; "//host", "/\\host" and absolute URLs no. */
  const target = from && /^\/(?![/\\])/.test(from) && from !== "/login" ? from : "/";
  if (status === "loading") return <div className="boot" role="status">{t("common.loading")}</div>;
  if (status === "authed") return <Navigate to={target} replace />;
  if (setup.data?.needsSetup && !setup.isFetching && !setup.isError) return <Navigate to="/setup" replace />; // only on a fresh answer, never on a stale one

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(id.trim(), password);
    } catch (err) {
      const key = err instanceof ApiError && err.code !== "network" ? `error.${err.code}` : "";
      const known = key ? t(key) : "";
      setError(known && known !== key ? known : err instanceof Error ? err.message : t("common.error"));
      setBusy(false);
    }
  }

  return (
    <main className="login" data-testid="page-login">
      <div className="login-card">
        <div className="login-brand">
          <span className="brand-mark" aria-hidden="true" style={markStyle} />
          <span className="login-brand-text">
            {t("app.name")}
            {subtitle ? <span className="brand-sub" data-testid="brand-subtitle">{subtitle}</span> : null}
          </span>
        </div>
        <form className="card card-body stack" onSubmit={submit} aria-labelledby="login-title">
          <div>
            <h1 className="section-title" id="login-title">{t("login.title")}</h1>
            <p className="page-sub">{t("login.sub")}</p>
          </div>
          {signOutNotSaved ? <p className="login-error" role="alert">{t("login.notSaved")}</p> : null}
          <div className="field">
            <label className="label" htmlFor="login-id">{t("login.id")}</label>
            <input className="input" id="login-id" name="id" autoComplete="username" autoCapitalize="none" required maxLength={64} value={id} onChange={(e) => setId(e.target.value)} />
          </div>
          <div className="field">
            <label className="label" htmlFor="login-password">{t("login.password")}</label>
            <input className="input" id="login-password" name="password" type="password" autoComplete="current-password" required maxLength={256} value={password} onChange={(e) => setPassword(e.target.value)} />
          </div>
          {error ? <p className="login-error" role="alert">{error}</p> : null}
          <button className="btn btn-primary" type="submit" disabled={busy}>{t(busy ? "login.submitting" : "login.submit")}</button>
        </form>
      </div>
    </main>
  );
}
