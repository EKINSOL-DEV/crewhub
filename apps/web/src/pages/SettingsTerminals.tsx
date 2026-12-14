/* Settings > Profile > Terminals (owner only, CL-246/269 C): make a login code for your own terminal, and the logins that exist. The password is asked again; the code is shown ONCE with its
   5-minute clock and the line to type. It lives only in this page's memory (never storage, a draft, a log or the URL): leaving the page, Done or its expiry drops it. */
import { useEffect, useState, type FormEvent } from "react";
import { Navigate } from "react-router-dom";
import { ApiError } from "../api/client";
import { useCliLogins, useCreateCode, useRevokeAllLogins, useRevokeLogin, type LoginOut } from "../api/ownerLogin";
import { useT } from "../i18n";
import { MissingHint, terminalsChecks } from "../components/MissingHint";
import { useSession } from "../state/session";
import { Button, Card, Chip, Field } from "../components/primitives";
import { ConfirmRow, useConfirm } from "../components/settings/confirm";
import { formatFuture, formatMoment } from "../lib/time";
import { useToast } from "../components/Toast";
import "../components/ownerlogin/ownerlogin.css";

function Countdown({ until, onEnd }: { until: string; onEnd: () => void }) {
  const { t } = useT();
  const [now, setNow] = useState(() => Date.now());
  const left = Math.max(0, Math.round((Date.parse(until) - now) / 1000));
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(id); }, []);
  useEffect(() => { if (left === 0) onEnd(); }, [left, onEnd]);
  return <span role="timer" data-testid="code-clock">{t("terminals.code.left", { time: `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}` })}</span>;
}

function LoginRow({ login }: { login: LoginOut }) {
  const { t, lang } = useT();
  const { toastError } = useToast();
  const revoke = useRevokeLogin();
  const confirm = useConfirm();
  const live = login.revokedAt === null && Date.parse(login.expiresAt) > Date.now();
  return (
    <li className="terminal-login" data-testid={`login-${login.id}`} data-live={live}>
      <span className="cell-mono">{login.fingerprint}</span>
      <span>{login.label} <span className="subtle">({t("terminals.unverified")})</span></span>
      <span className="subtle">{t("terminals.created", { at: formatMoment(login.createdAt, { lang }) })} · {t("terminals.expires", { at: formatFuture(t, login.expiresAt, { lang, sentence: true }) })} · {login.lastUsedAt ? t("terminals.used", { at: formatMoment(login.lastUsedAt, { lang }) }) : t("terminals.neverUsed")}</span>
      {login.revokedAt ? <Chip>{t("terminals.revoked")}</Chip> : !live ? <Chip>{t("terminals.ended")}</Chip>
        : confirm.open
          ? <ConfirmRow confirm={confirm} disabled={revoke.isPending} question={t("terminals.revoke.question", { label: login.label })} onConfirm={() => revoke.mutate(login.id, { onError: toastError })} />
          : <Button variant="danger" size="sm" ref={confirm.trigger} aria-label={t("terminals.revoke.for", { label: login.label })} onClick={confirm.ask}>{t("terminals.revoke")}</Button>}
    </li>
  );
}

export function SettingsTerminalsPage() {
  const { t } = useT();
  const { isOwner } = useSession();
  const { toast, toastError } = useToast();
  const logins = useCliLogins(isOwner);
  const make = useCreateCode();
  const revokeAll = useRevokeAllLogins();
  const all = useConfirm();
  const [password, setPassword] = useState("");
  const [wrong, setWrong] = useState(false);
  const code = make.data ?? null;
  useEffect(() => () => make.reset(), []); // eslint-disable-line react-hooks/exhaustive-deps -- leaving the page drops the code
  if (!isOwner) return <Navigate to="/settings/profile" replace />;
  function submit(e: FormEvent) {
    e.preventDefault();
    setWrong(false);
    make.mutate(password, {
      onSuccess: () => setPassword(""),
      onError: (err) => {
        const why = err instanceof ApiError ? err.code : "";
        if (why === "bad_credentials") setWrong(true);
        else if (why === "too_many_codes" || why === "too_many_attempts") toast(t("terminals.tooMany"));
        else toastError(err);
      },
    });
  }
  const list = logins.data ?? [];
  return (
    <section className="narrow" data-testid="settings-terminals">
      <Card as="form" onSubmit={submit} aria-labelledby="terminals-code-title">
        <Card.Header title={t("terminals.make")} titleId="terminals-code-title" />
        <Card.Body className="stack">
          <p className="hint">{t("terminals.make.text")}</p>
          {code ? (
            <div className="wizard-group" data-testid="code-shown" role="status">
              <Field control="code" id="terminal-line" label={t("terminals.line")} value={'eval "$(crewhub login)"'} />
              <Field control="code" id="terminal-code" label={t("terminals.codeLabel")} value={code.code} hint={`${t("terminals.codeHint")} ${t("terminals.once")}`} />
              <p className="hint"><Countdown until={code.expiresAt} onEnd={() => make.reset()} /></p>
              <div><Button size="sm" onClick={() => make.reset()}>{t("terminals.done")}</Button></div>
            </div>
          ) : (
            <>
              <Field label={t("terminals.password")} id="terminal-password" type="password" autoComplete="current-password" required maxLength={256} value={password} onChange={(e) => setPassword(e.target.value)} error={wrong ? t("settings.passwordWrong") : undefined} />
              <div className="cluster"><Button variant="primary" size="sm" type="submit" disabled={make.isPending || password === ""}>{t("terminals.make.button")}</Button><MissingHint checks={terminalsChecks(password)} /></div>
            </>
          )}
        </Card.Body>
      </Card>
      <Card as="section" aria-labelledby="terminals-list-title">
        <Card.Header title={t("terminals.list")} titleId="terminals-list-title" action={list.some((l) => l.revokedAt === null) ? (all.open
          ? <ConfirmRow confirm={all} disabled={revokeAll.isPending} question={t("terminals.revokeAll.question")} onConfirm={() => revokeAll.mutate(undefined, { onSuccess: (r) => toast(t("terminals.revokedAll", { n: r.revoked })), onError: toastError })} />
          : <Button size="sm" variant="danger" ref={all.trigger} onClick={all.ask}>{t("terminals.revokeAll")}</Button>) : undefined} />
        {list.length === 0 ? <Card.Body><p className="hint" data-testid="no-logins">{t("terminals.none")}</p></Card.Body> : <ul className="list" aria-label={t("terminals.list")}>{list.map((l) => <LoginRow key={l.id} login={l} />)}</ul>}
      </Card>
    </section>
  );
}
