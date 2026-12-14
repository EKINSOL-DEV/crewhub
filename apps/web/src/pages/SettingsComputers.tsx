/* /settings/computers (admin): THIS computer, in plain words (CL-459 points 5 to 7). CL-768: crewhub works with one computer, the one
   the server marks as this install's own (`thisComputer`); other computers recorded earlier are not shown, and one sentence says so.
   Polls every 30 s while open and refetches on the `host.reported` event; the ages tick on their own between two polls. */
import { useTools } from "../api/tools";
import { Card } from "../components/primitives";
import AdminOnly from "../components/settings/AdminOnly";
import { ComputerCard } from "../components/tools/ComputerCards";
import { thisComputer } from "../components/tools/computersModel";
import { useNow } from "../components/tools/HostCard";
import { useTeam } from "../api/team";
import { LoadError } from "../components/LoadError";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { PhoneFlow } from "../mobile/flow";
import { useSession } from "../state/session";

export default function SettingsComputersPage() {
  const { t } = useT();
  const { isAdmin } = useSession();
  const tools = useTools(isAdmin);
  const team = useTeam();
  const phone = usePageLayout(); // CL-474: on a phone nothing here starts or runs anything on a computer: the commands and Add computer are left out (mobile/flow.tsx)
  const now = useNow();
  const { host, others } = thisComputer(tools.data);
  return (
    <AdminOnly>
      <PhoneFlow value={phone}>
        <section className="stack" data-testid="settings-computers" aria-label={t("computers.page")}>
          <p className="subtle">{t("computers.intro")}</p>
          {others > 0 ? <Card variant="notice" role="status" data-testid="computers-others"><Card.Body><p className="notice-text"><span className="notice-title">{t("computers.others", { n: others })}</span></p></Card.Body></Card> : null}
          {tools.isError ? <LoadError query={tools} what={t("computers.loadError")} />
            : !tools.data ? <p role="status">{t("common.loading")}</p>
            : host === null ? <Card data-testid="computers-empty"><Card.Body><Card.Title level={2}>{t("computers.empty.title")}</Card.Title><p>{t(phone ? "computers.empty.textPhone" : "computers.empty.text")}</p></Card.Body></Card>
            : <div className="tools-view"><ComputerCard host={host} now={now} team={team.data} /></div>}
        </section>
      </PhoneFlow>
    </AdminOnly>
  );
}
