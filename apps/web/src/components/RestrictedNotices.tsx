/* CL-856: what is new about a restricted person's own requests. They have no stream and no settings page, so the notices come with the
   Intake directory (asked every minute) and stay here until the person marks them as seen. A browser that may shows them too. */
import { useEffect, useRef, useState } from "react";
import type { NavigateFunction } from "react-router-dom";
import { useT } from "../i18n";
import { useDirectory, type IntakeNotice } from "../intake/Directory";
import { intakePath } from "../intake/navigation";
import { browserEnv, devicePermission, enableDevice, type NotifierEnv } from "../state/notifier";
import { Button, Card, Chip } from "./primitives";

const SEEN = "chl.intake.seen.";
const stored = (person: string) => {
  try {
    return localStorage.getItem(SEEN + person) ?? "";
  } catch {
    return "";
  }
};

export function RestrictedNotices({ navigate, env }: { navigate: NavigateFunction; env?: NotifierEnv }) {
  const directory = useDirectory();
  if (!directory) return null;
  return <Notices key={directory.personId} person={directory.personId} notices={directory.notices} navigate={navigate} env={env} />;
}

function Notices({ person, notices, navigate, env }: { person: string; notices: IntakeNotice[]; navigate: NavigateFunction; env?: NotifierEnv }) {
  const { t } = useT();
  const [seen, setSeen] = useState(() => stored(person));
  const [permission, setPermission] = useState(devicePermission);
  const told = useRef<string | null>(null);
  const fresh = notices.filter((notice) => notice.at > seen);
  const newest = notices[0]?.at ?? "";
  useEffect(() => {
    const before = told.current;
    told.current = newest > (before ?? "") ? newest : before ?? "";
    if (before === null) return; // what waited already is on the page
    const browser = env ?? browserEnv(() => undefined, { shouldShow: () => true });
    if (!browser.enabled() || !browser.background()) return;
    for (const notice of notices.filter((row) => row.at > before)) {
      browser.show({
        title: notice.key, body: t(`notify.intake.${notice.what}`), tag: `intake-${notice.key}-${notice.at}`,
        onClick: () => navigate(`${intakePath(notice.project, { name: "requests" })}#${notice.key}`),
      });
    }
  }, [newest, notices, env, navigate, t]);
  if (!fresh.length) return null;
  const done = () => {
    setSeen(newest);
    try {
      localStorage.setItem(SEEN + person, newest);
    } catch {
      /* private mode: they come back at the next visit */
    }
  };
  return (
    <Card variant="notice" as="section" aria-labelledby="intake-news">
      <Card.Header title={t("notify.intake.news")} titleId="intake-news" />
      <Card.Body className="stack">
        <ul role="status">
          {fresh.map((notice) => <li key={notice.key + notice.at + notice.what}><Chip.Link type="ticket" to={`${intakePath(notice.project, { name: "requests" })}#${notice.key}`} linkKey={notice.key} /> {t(`notify.intake.${notice.what}`)}</li>)}
        </ul>
        <div className="cluster">
          <Button size="sm" onClick={done}>{t("notify.intake.seen")}</Button>
          {permission === "default" ? <Button size="sm" variant="ghost" onClick={() => void enableDevice().then(setPermission)}>{t("notify.intake.browser")}</Button> : null}
        </div>
      </Card.Body>
    </Card>
  );
}
