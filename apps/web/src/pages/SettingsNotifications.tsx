/* /settings/notifications (browser notifications on this browser), /troubleshooting, /alerts (what to be notified about) and /dnd (do not disturb): one page per side-menu item. */
import { useEffect, useMemo, useState } from "react";
import { Navigate } from "react-router-dom";
import type { NotifyType } from "../api/types";
import { Icon } from "../components/Icon";
import { LoadError } from "../components/LoadError";
import { Button, Card, Field } from "../components/primitives";
import { useNotificationPrefs, usePatchNotifications } from "../api/me";
import { formatUntil, notifyTypesFor, inOneHour, tomorrowMorning, useDndUntil } from "../components/settings/notifications";
import { currentPlatform, useTestNotification, type Platform, type TestTrouble } from "../components/settings/testNotification";
import { useToast } from "../components/Toast";
import { useT } from "../i18n";
import { useDirectory } from "../intake/Directory";
import { askApp, appState, subscribeApp } from "../state/appBridge";
import { useSession } from "../state/session";
import { DEVICE_EVENT, deviceSwitchedOff, devicePermission, enableDevice, setDeviceSwitch, type DevicePermission } from "../state/notifier";
import "../components/settings/notifications.css";

/* The browser's permission and this browser's own switch; both can change outside this page (site settings, another tab). */
function useDevice() {
  const read = () => ({ permission: devicePermission(), off: deviceSwitchedOff() });
  const [state, setState] = useState(read);
  useEffect(() => {
    const update = () => setState(read());
    window.addEventListener(DEVICE_EVENT, update);
    window.addEventListener("storage", update);
    window.addEventListener("focus", update);
    let status: PermissionStatus | undefined;
    void navigator.permissions?.query({ name: "notifications" }).then((s) => {
      status = s;
      s.addEventListener("change", update);
    }, () => undefined);
    return () => {
      window.removeEventListener(DEVICE_EVENT, update);
      window.removeEventListener("storage", update);
      window.removeEventListener("focus", update);
      status?.removeEventListener("change", update);
    };
  }, []);
  return state;
}

/* The steps for the system this browser runs on; every system when it is unknown. */
function TroubleshootPanel({ platform, dnd, why, headingLevel = 3 }: { platform: Platform | null; dnd: boolean; why: TestTrouble | null; headingLevel?: 2 | 3 }) {
  const { t } = useT();
  const groups: { key: string; title: string; steps: string[] }[] = [];
  if (platform !== "windows") groups.push({ key: "mac", title: t("notify.trouble.mac.title"), steps: [t("notify.trouble.mac.1"), t("notify.trouble.mac.2")] });
  if (platform !== "mac") groups.push({ key: "windows", title: t("notify.trouble.windows.title"), steps: [t("notify.trouble.windows.1"), t("notify.trouble.windows.2")] });
  groups.push({ key: "chrome", title: t("notify.trouble.chrome.title"), steps: [t("notify.trouble.chrome.1")] });
  if (dnd) groups.push({ key: "dnd", title: t("notify.trouble.dnd.title"), steps: [t("notify.trouble.dnd.1")] });
  return (
    <Card as="section" aria-labelledby="notify-trouble-title" data-testid="notify-trouble">
      <Card.Header title={t("notify.trouble.title")} titleId="notify-trouble-title" headingLevel={headingLevel} />
      <Card.Body className="stack">
        {why === "refused" ? <p className="hint" role="alert" data-testid="notify-test-failed">{t("notify.device.testFailed")}</p> : null}
        {why === "error" ? <p className="hint" role="alert">{t("notify.test.error")}</p> : null}
        {why === "hidden" ? <p className="hint" data-testid="notify-trouble-why">{t("notify.test.hidden")}</p> : null}
        {why === "no-show" ? <p className="hint">{t("notify.test.noShow")}</p> : null}
        <p className="hint">{t("notify.trouble.intro")}</p>
        {groups.map((g) => (
          <div key={g.key} data-testid={`notify-trouble-${g.key}`}>
            <h4 className="trouble-title">{g.title}</h4>
            <ul className="trouble-steps">
              {g.steps.map((step) => (
                <li key={step} className="hint">{step}</li>
              ))}
            </ul>
          </div>
        ))}
      </Card.Body>
    </Card>
  );
}

function DeviceCard({ dnd }: { dnd: boolean }) {
  const { t } = useT();
  const { permission, off } = useDevice();
  const [asking, setAsking] = useState(false);
  const ask = async () => {
    setAsking(true);
    try {
      await enableDevice();
    } finally {
      setAsking(false);
    }
  };
  const testCopy = useMemo(() => ({ title: t("notify.title"), body: t("notify.device.testBody") }), [t]);
  const test = useTestNotification(testCopy);
  const body: Record<DevicePermission, React.ReactNode> = {
    unsupported: <p className="hint" data-testid="notify-device-state" data-state="unsupported">{t("notify.device.unsupported")}</p>,
    default: (
      <div className="stack" data-testid="notify-device-state" data-state="default">
        <p className="hint">{t("notify.device.default")}</p>
        <div><Button variant="primary" size="sm" disabled={asking} icon={<Icon name="bell" size="sm" />} onClick={() => void ask()}>{t(asking ? "notify.device.enabling" : "notify.device.enable")}</Button></div>
      </div>
    ),
    denied: (
      <div className="stack" role="alert" data-testid="notify-device-state" data-state="denied">
        <p className="hint">{t("notify.device.denied")}</p>
        <p className="hint">{t("notify.device.deniedHow")}</p>
      </div>
    ),
    granted: off ? (
      <div className="stack" data-testid="notify-device-state" data-state="paused">
        <p className="hint">{t("notify.device.paused")}</p>
        <div><Button size="sm" onClick={() => setDeviceSwitch(true)}>{t("notify.device.turnOn")}</Button></div>
      </div>
    ) : (
      <div className="stack" data-testid="notify-device-state" data-state="on">
        <p className="hint">{t("notify.device.on")}</p>
        <div className="row-actions">
          <Button size="sm" disabled={test.phase === "sending"} onClick={test.send}>{t("notify.device.test")}</Button>
          <Button size="sm" onClick={() => setDeviceSwitch(false)}>{t("notify.device.turnOff")}</Button>
        </div>
        {test.phase === "sending" ? <p className="hint" role="status" data-testid="notify-test-state" data-state="sending">{t("notify.test.sending")}</p> : null}
        {test.phase === "asking" ? (
          <div className="stack" role="status" data-testid="notify-test-state" data-state="asking">
            <p className="hint">{t("notify.test.asking")}</p>
            <div className="row-actions">
              <Button size="sm" variant="primary" onClick={() => test.answer(true)}>{t("notify.test.yes")}</Button>
              <Button size="sm" onClick={() => test.answer(false)}>{t("notify.test.no")}</Button>
            </div>
          </div>
        ) : null}
        {test.phase === "seen" ? <p className="hint" role="status" data-testid="notify-test-state" data-state="seen">{t("notify.test.seen")}</p> : null}
        {test.phase === "trouble" ? <TroubleshootPanel platform={currentPlatform()} dnd={dnd} why={test.trouble} /> : null}
      </div>
    ),
  };
  return (
    <Card as="section" aria-labelledby="notify-device-title">
      <Card.Header title={t("notify.device.title")} titleId="notify-device-title" />
      <Card.Body className="stack">{body[permission]}</Card.Body>
    </Card>
  );
}

function Page({ id, children }: { id: string; children: React.ReactNode }) {
  return (
    <section className="narrow" data-testid={id}>
      <div className="settings-stack">{children}</div>
    </section>
  );
}

/* Inside the desktop app (CL-453) the browser's permission, button and test do not apply: the page says what the app will do, in app words, and offers nothing that may not work. */
function useAppState() {
  const [state, setState] = useState(appState);
  useEffect(() => {
    setState(appState());
    return subscribeApp(() => setState(appState()));
  }, []);
  return state;
}

function AppCard() {
  const { t } = useT();
  const state = useAppState();
  const { off } = useDevice();
  let body: React.ReactNode;
  if (state === "not_asked") {
    body = (
      <div className="stack" data-testid="notify-app-state" data-state="not_asked">
        <p className="hint">{t("notify.app.default")}</p>
        <div><Button variant="primary" size="sm" icon={<Icon name="bell" size="sm" />} onClick={() => askApp("ask")}>{t("notify.app.enable")}</Button></div>
      </div>
    );
  } else if (state === "denied") {
    body = (
      <div className="stack" role="alert" data-testid="notify-app-state" data-state="denied">
        <p className="hint">{t("notify.app.denied")}</p>
        <p className="hint">{t("notify.app.deniedHow")}</p>
      </div>
    );
  } else if (state === "authorized" || state === "provisional") {
    body = off ? (
      <div className="stack" data-testid="notify-app-state" data-state="paused">
        <p className="hint">{t("notify.app.paused")}</p>
        <div><Button size="sm" onClick={() => setDeviceSwitch(true)}>{t("notify.app.turnOn")}</Button></div>
      </div>
    ) : (
      <div className="stack" data-testid="notify-app-state" data-state="on">
        <p className="hint">{t("notify.app.on")}</p>
        {state === "provisional" ? <p className="hint">{t("notify.app.quiet")}</p> : null}
        <div className="row-actions">
          <Button size="sm" onClick={() => askApp("test")}>{t("notify.app.test")}</Button>
          <Button size="sm" onClick={() => setDeviceSwitch(false)}>{t("notify.app.turnOff")}</Button>
        </div>
      </div>
    );
  } else {
    /* the app does not say (a window outside the app, a build without the native part, an app macOS gives no prompt): "not available yet" */
    body = <p className="hint" data-testid="notify-app-state" data-state="unavailable">{t("notify.app.soon")}</p>;
  }
  return (
    <Card as="section" aria-labelledby="notify-app-title" data-testid="notify-app">
      <Card.Header title={t("notify.app.title")} titleId="notify-app-title" />
      <Card.Body className="stack">{body}</Card.Body>
    </Card>
  );
}

export function SettingsNotificationsPage() {
  const { t } = useT();
  const { isDesktop } = useSession();
  const prefs = useNotificationPrefs();
  const until = useDndUntil(prefs.data);
  return (
    <Page id="settings-notifications">
      <p className="hint">{t(isDesktop ? "notify.app.intro" : "notify.intro")}</p>
      {isDesktop ? <AppCard /> : <DeviceCard dnd={until !== null} />}
    </Page>
  );
}

export function SettingsTroubleshootingPage() {
  const { isDesktop } = useSession();
  const prefs = useNotificationPrefs();
  const until = useDndUntil(prefs.data);
  if (isDesktop) return <Navigate to="/settings/notifications" replace />; // the browser's own steps (Chrome, site permission) are not the app's
  return (
    <Page id="settings-notify-trouble">
      <TroubleshootPanel platform={currentPlatform()} dnd={until !== null} why={null} headingLevel={2} />
    </Page>
  );
}

export function SettingsAlertsPage() {
  const { t } = useT();
  const { isDesktop, isOwner, isAdmin } = useSession();
  const hasIntake = (useDirectory()?.projects.length ?? 0) > 0;
  const { toastError } = useToast();
  const prefs = useNotificationPrefs();
  const patch = usePatchNotifications();
  /* A switch flips at once (a controlled box waits for the server otherwise); the saved answer takes over when it lands. */
  const [pending, setPending] = useState<Partial<Record<NotifyType, boolean>>>({});
  const setType = (type: NotifyType, on: boolean) => {
    setPending((p) => ({ ...p, [type]: on }));
    patch.mutate(
      { types: { [type]: on } },
      { onError: toastError, onSettled: () => setPending((p) => Object.fromEntries(Object.entries(p).filter(([k]) => k !== type))) },
    );
  };
  return (
    <Page id="settings-notify-alerts">
      <Card as="section" aria-labelledby="notify-types-title">
        <Card.Header title={t("notify.types.title")} titleId="notify-types-title" />
        <Card.Body className="stack">
          <p className="hint">{t(isDesktop ? "notify.types.hintApp" : "notify.types.hint")}</p>
          <LoadError query={prefs} what={t("notify.loadError")} />
          <ul className="notify-types" data-testid="notify-types">
            {notifyTypesFor(isOwner, isAdmin, hasIntake).map((type) => (
              <li key={type}>
                <Field
                  control="checkbox"
                  id={`notify-${type}`}
                  label={t(`notify.type.${type}`)}
                  hint={t(`notify.type.${type}.hint`)}
                  checked={pending[type] ?? prefs.data?.types[type] ?? false}
                  disabled={!prefs.data}
                  onChange={(e) => setType(type, e.target.checked)}
                />
              </li>
            ))}
          </ul>
        </Card.Body>
      </Card>
    </Page>
  );
}

export function SettingsDndPage() {
  const { t } = useT();
  const { isDesktop } = useSession();
  const { toastError } = useToast();
  const prefs = useNotificationPrefs();
  const patch = usePatchNotifications();
  const until = useDndUntil(prefs.data);
  const setDnd = (to: Date | null) => patch.mutate({ dndUntil: to ? to.toISOString() : null }, { onError: toastError });
  return (
    <Page id="settings-notify-dnd">
      <Card as="section" aria-labelledby="notify-dnd-title">
        <Card.Header title={t("notify.dnd.title")} titleId="notify-dnd-title" />
        <Card.Body className="stack">
          <p className="hint" data-testid="notify-dnd-state" data-active={until ? "" : undefined}>
            {until ? t("notify.dnd.until", { time: formatUntil(t, until) }) : t("notify.dnd.off")}
          </p>
          <div className="row-actions">
            <Button size="sm" icon={<Icon name="bell-off" size="sm" />} onClick={() => setDnd(inOneHour())}>{t("notify.dnd.hour")}</Button>
            <Button size="sm" icon={<Icon name="bell-off" size="sm" />} onClick={() => setDnd(tomorrowMorning())}>{t("notify.dnd.tomorrow")}</Button>
            {until ? <Button size="sm" icon={<Icon name="bell" size="sm" />} onClick={() => setDnd(null)}>{t("notify.dnd.clear")}</Button> : null}
          </div>
          <p className="hint">{t(isDesktop ? "notify.dnd.hintApp" : "notify.dnd.hint")}</p>
        </Card.Body>
      </Card>
    </Page>
  );
}
