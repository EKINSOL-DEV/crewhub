/* "Attach existing…" (CL-37): the ticket picker (T68) over the project's tickets that are in no milestone, checked one by one
   and attached together. A ticket that is in another milestone is moved there from its own page (M8), not from here. */
import { useState } from "react";
import { ApiError } from "../../api/client";
import type { Milestone } from "../../api/types";
import { useT } from "../../i18n";
import { MissingHint, attachChecks } from "../MissingHint";
import { Button } from "../primitives";
import { TicketPicker } from "../ticket/TicketPicker";
import { useToast } from "../Toast";
import { useAttachTickets } from "../../api/milestones";

export function AttachMenu({ milestone: m, slug }: { milestone: Milestone; slug: string }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const [picked, setPicked] = useState<Record<string, number>>({}); // id → version the person saw
  const [round, setRound] = useState(0); // a new picker (an empty text) after every attach
  const attach = useAttachTickets(slug, m.id);
  const ids = Object.keys(picked);
  const submit = () =>
    attach.mutate(
      { revision: m.revision, tickets: ids.map((id) => ({ id, version: picked[id] })) },
      {
        onSuccess: (data) => {
          setPicked({});
          setRound((n) => n + 1);
          toast(t(data.attached.length === 1 ? "milestones.attach.done.one" : "milestones.attach.done", { n: data.attached.length }));
        },
        onError: (e) => {
          if (e instanceof ApiError && e.code === "snapshot_stale") {
            setPicked({});
            toast(t("milestones.attach.stale"));
          } else if (e instanceof ApiError && e.code === "version_conflict") toast(t("milestones.conflict"));
          else toastError(e);
        },
      },
    );
  return (
    <div className="milestone-attach" role="group" aria-label={t("milestones.attach")} data-testid="attach">
      <TicketPicker
        key={round}
        label={t("milestones.attach.search")}
        placeholder={t("milestones.attach.placeholder")}
        name={t("milestones.attach.list")}
        projectKey={m.key.slice(0, m.key.lastIndexOf("-"))}
        scope={{ project: slug, milestone: "none" }}
        picked={ids}
        limit={20}
        onPick={(r) =>
          setPicked((p) => {
            const { [r.id]: had, ...rest } = p;
            return had === undefined ? { ...p, [r.id]: r.version } : rest;
          })
        }
      />
      <Button variant="primary" disabled={ids.length === 0 || attach.isPending} onClick={submit}>
        {t(ids.length === 1 ? "milestones.attach.submit.one" : "milestones.attach.submit", { n: ids.length })}
      </Button>
      <MissingHint checks={attachChecks(ids.length)} />
    </div>
  );
}
