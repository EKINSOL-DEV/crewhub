/* CL-854: for the admins, on the dashboard and under Settings > Plugins: the plugins whose check needs them: it is not asked now, so changes go through without it, or it is slow and everybody waits for it. */
import { usePlugins } from "../api/plugins";
import { Button, Card } from "../components/primitives";
import { useT } from "../i18n";
import { useSession } from "../state/session";

export function CheckTrouble({ link = false }: { link?: boolean }) {
  const { isAdmin } = useSession();
  return isAdmin ? <Trouble link={link} /> : null;
}

function Trouble({ link }: { link: boolean }) {
  const { t } = useT();
  const found = usePlugins().data?.checkTrouble ?? [];
  if (found.length === 0) return null;
  return (
    <Card as="section" aria-labelledby="check-trouble-title" data-testid="check-trouble">
      <Card.Header title={t("plugins.check.title")} titleId="check-trouble-title" />
      <Card.Body className="stack">
        {found.map((p) => <p key={p.id}>{t(`plugins.check.${p.state}`, { name: p.title, n: p.times })}</p>)}
        {link ? <div className="cluster"><Button size="sm" to="/settings/plugins">{t("plugins.check.open")}</Button></div> : null}
      </Card.Body>
    </Card>
  );
}
