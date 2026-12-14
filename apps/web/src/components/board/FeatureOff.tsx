/* A project page whose feature is switched off (Releases, Milestones): the project's tabs stay, and the shared notice says what is off and who can turn it on. An admin gets the
   way there: one Button to the project's Features settings. */
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Notice, type NoticeWay } from "../Notice";

/** The admin's way to the project's Features settings; nobody else gets one. */
function featuresWay(isAdmin: boolean, slug: string, label: string): NoticeWay | undefined {
  return isAdmin ? { label, to: `/settings/projects/${encodeURIComponent(slug)}/features` } : undefined;
}

export function FeatureOff({ slug, title, text, testId }: { slug: string; title: string; text: string; testId: string }) {
  const { t } = useT();
  const { isAdmin } = useSession();
  return <Notice title={title} text={text} way={featuresWay(isAdmin, slug, t("project.features.open"))} testId={testId} alert={false} />;
}
