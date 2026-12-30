import { Time } from "../components/Time";
import { useT } from "../i18n";

/** Who published a version, and when. The rules a project starts with were published by nobody. */
export function Published({ version }: { version: { author: string; publishedAt: string | null } }) {
  const { t } = useT();
  return version.publishedAt ? <p className="muted">{t("intake.author", { name: version.author })} · <Time iso={version.publishedAt} /></p> : null;
}
