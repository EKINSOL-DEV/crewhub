import { Notice } from "../components/Notice";
import { useT } from "../i18n";

export default function NotFoundPage() {
  const { t } = useT();
  return (
    <main className="page" data-testid="page-notfound">
      <Notice heading alert={false} title={t("notfound.title")} text={t("notfound.text")} way={{ label: t("notfound.home"), to: "/" }} />
    </main>
  );
}
