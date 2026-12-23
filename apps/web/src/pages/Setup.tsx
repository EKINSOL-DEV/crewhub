/* /setup: the first admin of a fresh install (CL-43 O2b, PLAN-onboarding §2.1). Public, outside the shell, a centred Card like /login.
   `GET /api/setup/status` says whether it is still open; `POST /api/setup/admin {token, id, name, password}` makes the account and
   signs the browser in. The token is pasted into the form: it is never put in a URL the server sees, in storage, in a log or in a message, and no
   error repeats an input. The ONE other way in is the desktop app's `#code=` fragment (CL-297 S4): read once, then removed from the address. Nothing is loaded from another origin. Every refusal has its own static message (a `card-notice`). */
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { isFault, maybeSaved } from "../api/client";
import { useSetupAdmin, useSetupStatus } from "../api/setup";
import { Icon } from "../components/Icon";
import { GuidedRoad } from "../components/guided/GuidedRoad";
import { Button, Card, Field } from "../components/primitives";
import { useT } from "../i18n";
import { CommandOnly, PhoneFlow, PhoneScreen } from "../mobile/flow";
import { usePageLayout } from "../mobile/layout";
import { formatDayInFull } from "../lib/time";
import { useBrand } from "../state/brand";
import { useSession } from "../state/session";
import { expectedOwnerOf, fromHash, setupFailure, setupProblems, type SetupFailure } from "./setupRules";

export default function SetupPage() {
  const { t } = useT();
  const { subtitle, markStyle } = useBrand();
  const navigate = useNavigate();
  const { status: session } = useSession();
  const phone = usePageLayout(); // CL-474: the phone view is this page's own form in the phone screen; the one action stands at the bottom
  const status = useSetupStatus();
  const create = useSetupAdmin();
  const [handed] = useState(() => fromHash(window.location.hash));
  const [token, setToken] = useState(handed?.code ?? "");
  const [id, setId] = useState(handed?.id ?? "");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [tried, setTried] = useState(false);
  const [failure, setFailure] = useState<SetupFailure | null>(null);
  const [expected, setExpected] = useState<string | null>(null); // the id the server named in a refusal (CL-327)

  const problems = setupProblems({ token, id, name, password, repeat });
  const busy = create.pending;
  const alertRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (window.location.hash !== "") {
      // the code in the fragment (or anything else there) leaves the address bar and the history entry at once
      window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
    }
  }, []);
  useEffect(() => {
    if (failure) alertRef.current?.focus(); // a refusal is announced and focus goes to it, not to a button that may be gone
  }, [failure]);

  const road = handed !== null; // CL-419: the desktop app handed the code over: this is step 1 of the guided road (the code is not asked, the road goes on to /start)
  if (session === "authed") return <Navigate to={road ? "/start" : "/"} replace />;

  function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setTried(true);
    setFailure(null);
    const first = (["token", "id", "name", "password", "repeat"] as const).find((f) => problems[f]);
    if (first) return void document.getElementById(`setup-${first}`)?.focus();
    create
      .run({ token: token.trim(), id: id.trim().toLowerCase(), name: name.trim(), password })
      .then(() => {
        navigate(road ? "/start" : "/", { replace: true });
      })
      .catch((error: unknown) => {
        const owner = expectedOwnerOf(error);
        setExpected(owner); // the id comes from the refusal's details, only after the code was accepted
        setFailure(owner ? "owner" : setupFailure(error)); // someone else finished first (409): the message stays and says so
      });
  }

  const submitButton = (
    <Button variant="primary" type="submit" form="setup-form" aria-disabled={busy || undefined}>
      {busy ? <><span className="spinner" aria-hidden="true" />{t("setup.submitting")}</> : t("setup.submit")}
    </Button>
  );
  const body = (() => {
    if (status.isPending)
      return (
        <Card.Body className="stack">
          <h1 className="section-title" id="setup-title">{t("setup.title")}</h1>
          <p role="status">{t("setup.checking")}</p>
        </Card.Body>
      );
    if (status.isError && !status.data)
      return (
        <Card.Body className="stack">
          <h1 className="section-title" id="setup-title">{t("setup.title")}</h1>
          <Card variant="notice" state="attention" role="alert">
            <Card.Body>
              <p className="notice-text"><span className="notice-title"><Icon name="alert" size="sm" />{t("setup.statusError")}</span></p>
              <div className="notice-actions"><Button size="sm" onClick={() => void status.refetch()}>{t("setup.retry")}</Button></div>
            </Card.Body>
          </Card>
        </Card.Body>
      );
    if (status.data && !status.data.needsSetup)
      return (
        <Card.Body className="stack">
          <div>
            <h1 className="section-title" id="setup-title">{t("setup.done.title")}</h1>
            <p className="page-sub">{t("setup.done.text")}</p>
          </div>
          <Button variant="primary" to="/login">{t("setup.done.signin")}</Button>
        </Card.Body>
      );
    return (
      <form id="setup-form" className="card-body stack" method="post" onSubmit={submit} noValidate aria-labelledby="setup-title" aria-busy={busy || undefined}>
        <div>
          {road ? <p className="eyebrow">{t("guided.account.eyebrow")}</p> : null}
          <h1 className="section-title" id="setup-title">{road ? t("guided.account.title") : t("setup.title")}</h1>
          <p className="page-sub">{road ? t("guided.account.lead") : t("setup.sub")}</p>
        </div>
        {status.data?.earlierCopy ? (
          <Card variant="notice" state="attention" data-testid="setup-earlier">
            <Card.Body><p className="notice-text">{t("setup.earlier", { day: formatDayInFull(status.data.earlierCopy) })}</p></Card.Body>
          </Card>
        ) : null}
        {failure ? (
          <Card variant="notice" state="attention" role="alert" tabIndex={-1} ref={alertRef} data-testid="setup-error">
            <Card.Body>
              <p className="notice-text">
                <span className="notice-title"><Icon name="alert" size="sm" />{t(maybeSaved(failure) || failure === "network" ? "common.error" : "setup.error.title")}</span>
                <span className="notice-hint">{failure === "owner" ? t("setup.error.owner", { id: expected ?? "" }) : t(isFault(failure) ? `error.${failure}` : `setup.error.${failure}`)}</span>
              </p>
              {failure === "setup_done" ? <div className="notice-actions"><Button size="sm" to="/login">{t("setup.done.signin")}</Button></div> : null}
            </Card.Body>
          </Card>
        ) : null}
        {road ? null : (
          <Field id="setup-token" label={t("setup.token")} name="setup-token" autoComplete="off" autoCapitalize="none" spellCheck={false} data-1p-ignore data-lpignore="true" data-form-type="other" maxLength={80} value={token} onChange={(e) => setToken(e.target.value)} hint={<>{t("setup.token.hint")}<CommandOnly><br /><span className="subtle">{t("setup.token.hintOld")}</span></CommandOnly></>} error={tried && problems.token ? t("setup.token.bad") : undefined} autoFocus={handed === null} />
        )}
        <Field id="setup-id" label={t("setup.id")} name="username" autoComplete="username" autoCapitalize="none" spellCheck={false} maxLength={32} value={id} onChange={(e) => setId(e.target.value)} hint={t("setup.id.hint")} error={tried && problems.id ? t("setup.id.bad") : undefined} autoFocus={handed !== null && handed.id === ""} />
        <Field id="setup-name" label={t("setup.name")} name="name" autoComplete="name" maxLength={80} value={name} onChange={(e) => setName(e.target.value)} error={tried && problems.name ? t("setup.name.bad") : undefined} autoFocus={handed !== null && handed.id !== ""} />
        <Field id="setup-password" label={t("setup.password")} name="password" type="password" autoComplete="new-password" maxLength={256} value={password} onChange={(e) => setPassword(e.target.value)} hint={t("setup.password.hint")} error={tried && problems.password ? t("setup.password.bad") : undefined} />
        <Field id="setup-repeat" label={t("setup.repeat")} name="repeat" type="password" autoComplete="new-password" maxLength={256} value={repeat} onChange={(e) => setRepeat(e.target.value)} error={tried && problems.repeat ? t("setup.repeat.bad") : undefined} />
        {phone && !road ? null : submitButton}
      </form>
    );
  })();

  if (road)
    return (
      <div data-testid="page-setup">
        <PhoneFlow value={phone}>
          <GuidedRoad current="account">
            <Card as="section" feature className="guided-card" aria-labelledby="setup-title">{body}</Card>
          </GuidedRoad>
        </PhoneFlow>
      </div>
    );
  const formShown = status.data?.needsSetup === true;
  if (phone)
    return (
      <div data-testid="page-setup">
        <PhoneFlow value={true}>
          <PhoneScreen title={t("app.name")} sub={subtitle || undefined} mark={<span className="brand-mark" aria-hidden="true" style={markStyle} />} footer={formShown ? submitButton : undefined}>
            <Card as="section" aria-labelledby="setup-title">{body}</Card>
          </PhoneScreen>
        </PhoneFlow>
      </div>
    );
  return (
    <main className="login" data-testid="page-setup">
      <div className="login-card">
        <div className="login-brand">
          <span className="brand-mark" aria-hidden="true" style={markStyle} />
          <span className="login-brand-text">
            {t("app.name")}
            {subtitle ? <span className="brand-sub">{subtitle}</span> : null}
          </span>
        </div>
        <Card as="section" aria-labelledby="setup-title">{body}</Card>
      </div>
    </main>
  );
}
