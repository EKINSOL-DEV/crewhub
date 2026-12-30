/* Waiting on you (/waiting): the owner's requests from agents (CL-958), then the open tickets with waitingOn = me, filterable by project and priority (URL-synced). */
import { OwnerRequests } from "../components/waiting/OwnerRequests";
import { WaitingTable } from "../components/waiting/WaitingTable";
import { useT } from "../i18n";
import { useMedia, MOBILE } from "../state/media";
import WaitingPhone from "../mobile/pages/Waiting";
import "../components/board/board.css";
import "../components/waiting/waiting.css";

/* CL-474: under 40rem the phone view (src/mobile) shows the list; the desktop page below is unchanged. */
export default function WaitingPage() {
  return useMedia(MOBILE) ? <WaitingPhone /> : <DesktopWaiting />;
}

function DesktopWaiting() {
  const { t } = useT();
  return (
    <main data-testid="page-waiting">
      <div className="page page-waiting">
        <header className="page-header">
          <div>
            <h1 className="page-title">{t("waitingPage.title")}</h1>
            <p className="page-sub">{t("waitingPage.subtitle")}</p>
          </div>
        </header>
        <OwnerRequests />
        <WaitingTable />
      </div>
    </main>
  );
}
