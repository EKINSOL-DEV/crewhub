/* CL-416: the Team page shows the postman first, with its state (the same word as the notice above every page). The probe's own snapshot below shows the pane. */
import { usePostman } from "../../api/notices";
import type { PostmanState } from "../../api/types";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Card, Chip } from "../primitives";
import { useAuthed } from "../../api/session";

/* Literal keys (no template), so the i18n key check sees each one. */
const LABEL: Record<PostmanState, string> = {
  running: "postman.state.running",
  no_lane: "postman.state.no_lane",
  needs_login: "postman.state.needs_login",
  watcher_silent: "postman.state.watcher_silent",
  limited: "postman.state.limited",
  gone: "postman.state.gone",
  unknown: "postman.state.unknown",
};
const AGENT: Record<PostmanState, "working" | "blocked" | "unknown"> = { running: "working", no_lane: "blocked", needs_login: "blocked", watcher_silent: "unknown", limited: "blocked", gone: "blocked", unknown: "unknown" };

export function PostmanRow() {
  const { t } = useT();
  const state = usePostman(useAuthed()).data?.state;
  if (state === undefined) return null;
  return (
    <Card className="team-note" data-testid="team-postman" data-state={state}>
      <Card.Body>
        <p className="notice-text">
          <span className="notice-title"><Icon name="bot" size="sm" />{t("postman.team.title")}</span>
          <Chip.Dot tone={AGENT[state]}>{t(LABEL[state])}</Chip.Dot>
        </p>
      </Card.Body>
    </Card>
  );
}
