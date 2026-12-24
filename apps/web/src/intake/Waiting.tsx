/** On the first page: per project, how many Intake requests this person can do something with now. */
import { Link } from "react-router-dom";
import { useT } from "../i18n";
import { useDirectory } from "./Directory";
import { intakePath } from "./navigation";

export function useIntakeWaiting() {
  return (useDirectory()?.projects ?? []).filter((project) => project.waiting > 0);
}

export function IntakeWaiting() {
  const { t } = useT();
  return <>{useIntakeWaiting().map(({ slug, name, waiting }) => <p key={slug} className="page-sub">
    <Link to={intakePath(slug)}>{t(waiting === 1 ? "intake.home.one" : "intake.home.other", { n: waiting, project: name })}</Link>
  </p>)}</>;
}
