/* CL-524 S3: the dot on a board card and a list row: a comment newer than the signed-in person's read mark (the kit's `.dot` with the modifier `dot-new`). */
import { useT } from "../../i18n";

export function UnreadDot() {
  const { t } = useT();
  return <span className="dot dot-new" role="img" aria-label={t("board.card.newComments")} title={t("board.card.newComments")} data-testid="unread-dot" />;
}
