/* Route guard for admin sections: members opening the URL directly get the 403 state. The server enforces it too. */
import type { ReactNode } from "react";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";

export default function AdminOnly({ children }: { children: ReactNode }) {
  const { t } = useT();
  const { isAdmin } = useSession();
  if (isAdmin) return children;
  return (
    <div className="empty" data-testid="settings-forbidden" role="alert">
      <h2 className="empty-title">{t("settings.forbiddenTitle")}</h2>
      <p className="empty-text">{t("settings.forbidden")}</p>
    </div>
  );
}
