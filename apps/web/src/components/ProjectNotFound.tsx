/* CL-610.11: what a project's page says when the project does not exist (or is archived): the shared Notice (the kit's `.empty`: a title, one sentence, ONE Button), written once. It was a
   hand-written copy in a dozen pages. A not-found page gets a link back, never a retry. `text` replaces the default sentence where the area has its own wording; `back` the default
   "Go to the dashboard" (the dashboard lists the projects). */
import { useT } from "../i18n";
import { Notice, type NoticeWay } from "./Notice";

export function ProjectNotFound({ text, back }: Readonly<{ text?: string; back?: NoticeWay }>) {
  const { t } = useT();
  return <Notice title={t("board.notFound.title")} text={text ?? t("board.notFound.text")} way={back ?? { label: t("board.notFound.back"), to: "/" }} alert={false} />;
}
