import { useQuery } from "@tanstack/react-query";
import { intakeClient, type IntakeClient } from "../api/intake";
import { Card } from "../components/primitives";
import { useT } from "../i18n";
import { useDirectory } from "./Directory";
import { Messages } from "./Requests";

/** A separate conversation in the ticket. No comments, history or draft state are shared. */
export function TicketFollowups({ slug, ticketId }: { slug: string; ticketId: string }) {
  const directory = useDirectory();
  const project = directory?.projects.find((item) => item.slug === slug && item.pages.includes("inbox"));
  if (!directory || !project) return null;
  const api = intakeClient(project.projectId, directory.send);
  return <ReviewedMessages api={api} personId={directory.personId} ticketId={ticketId} />;
}

function ReviewedMessages({ api, personId, ticketId }: { api: IntakeClient; personId: string; ticketId: string }) {
  const { t } = useT();
  const result = useQuery({
    queryKey: ["intake-ticket", personId, api.projectId, ticketId],
    queryFn: () => api.ticketFollowups(ticketId),
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  if (result.isError) return <p role="status">{t("intake.followupsUnavailable")}</p>;
  if (!result.data?.length) return null;
  return <Card>
    <Card.Header title={t("intake.followupsTitle")} />
    <Card.Body className="stack intake-view"><Messages rows={result.data} /></Card.Body>
  </Card>;
}
