/* CL-854: for the admins, on the dashboard and under Settings > Plugins: the plugins that need them. The check of a plugin is not asked now, so changes go through without it, or it is slow and
   everybody waits for it. A built-in plugin that decides gives no answer now, so new work there is paused: `decides` is what the server knows already, and no plugin is asked for it. */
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
  const data = usePlugins().data;
  const checks = data?.checkTrouble ?? [];
  const paused = (data?.decides ?? []).filter((one) => one.by === "too_late" || one.by === "paused");
  if (checks.length + paused.length === 0) return null;
  return (
    <Card as="section" aria-labelledby="check-trouble-title" data-testid="check-trouble">
      <Card.Header title={t("plugins.check.title")} titleId="check-trouble-title" />
      <Card.Body className="stack">
        {checks.map((p) => <p key={p.id}>{t(`plugins.check.${p.state}`, { name: p.title, n: p.times })}</p>)}
        {paused.map((one) => <p key={`built-in ${one.id}`}>{t(`plugins.builtin.${one.by}`, { name: t(`settings.decides.${one.id}`) })}</p>)}
        {link || paused.length > 0 ? (
          <div className="cluster">
            {link && checks.length > 0 ? <Button size="sm" to="/settings/plugins">{t("plugins.check.open")}</Button> : null}
            {paused.length > 0 ? <Button size="sm" to="/settings/features">{t("plugins.builtin.open")}</Button> : null}
          </div>
        ) : null}
      </Card.Body>
    </Card>
  );
}
