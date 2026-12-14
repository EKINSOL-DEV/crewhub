/* CL-610.11: what a page says when its read failed: the shared Notice with a sentence that NAMES what failed ("The agents could not be loaded.") and "Try again", which only asks for the
   same GET again (`refetch`), never a write. Drawn only while the query is in error, so a page adds ONE line and no branch. `query` is any react-query result. */
import { useT } from "../i18n";
import { Notice } from "./Notice";

export function LoadError({ query, what }: Readonly<{ query: { isError: boolean; refetch: () => unknown }; what: string }>) {
  const { t } = useT();
  if (!query.isError) return null;
  return <Notice title={what} text={t("common.loadErrorText")} way={{ label: t("board.retry"), onClick: () => void query.refetch() }} />;
}
