/* CL-854: for the admins, on the dashboard and under Settings > Plugins: the plugins that need them. The check of a plugin is not asked now, so changes go through without it, or are refused when it is
   required; or it is slow and everybody waits for it. A built-in plugin that decides gives no answer now, so new work there is paused: `decides` is what the server knows already, and no plugin is asked for it. */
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
  /* its required checks have a line of their own, just before this one */
  const beside = (p: (typeof checks)[number]) => !p.state.endsWith("_required") && checks.some((one) => one.id === p.id && one.state.endsWith("_required"));
  const paused = (["too_late", "paused"] as const)
    .map((by) => ({ by, names: (data?.decides ?? []).filter((one) => one.by === by).map((one) => t(`settings.decides.${one.id}`)) }))
    .filter((cause) => cause.names.length > 0);
  if (checks.length + paused.length === 0) return null;
  return (
    <Card as="section" aria-labelledby="check-trouble-title" data-testid="check-trouble">
      <Card.Header title={t("plugins.check.title")} titleId="check-trouble-title" />
      <Card.Body className="stack">
        {checks.map((p) => <p key={`${p.id} ${p.state}`}>{t(`plugins.check.${p.state}${beside(p) ? ".others" : ""}`, { name: p.title, n: p.times })}</p>)}
        {paused.map(({ by, names }) => <p key={`built-in ${by}`}>{names.length === 1 ? t(`plugins.builtin.${by}`, { name: names[0]! }) : t(`plugins.builtin.${by}.more`, { names: names.join(", ") })}</p>)}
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
