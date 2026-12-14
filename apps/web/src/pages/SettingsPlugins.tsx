/* /settings/plugins (CL-259): the plugins built into this installation, and per project whether each is ON. Installing is a
   deploy (nothing here installs); a human admin switches a plugin on or off per project, everyone else sees the state.
   Made of primitives only: a Card per plugin, a Field (checkbox variant, a switch) per project, a Chip for the state. */
import "../plugins/plugins.css";
import { useT } from "../i18n";
import { ApiError } from "../api/client";
import { useProjectsAuthed } from "../components/board/queries";
import { Card, Chip, Field } from "../components/primitives";
import { useToast } from "../components/Toast";
import { PluginSecrets } from "../plugins/PluginSecrets";
import { usePlugins, useSwitchPlugin } from "../api/plugins";
import type { PluginOut } from "../plugins/types";
import { useSession } from "../state/session";

function ProjectSwitch({ plugin, slug, name }: { plugin: PluginOut; slug: string; name: string }) {
  const { t } = useT();
  const { isAdmin } = useSession();
  const { toast } = useToast();
  const state = usePlugins(slug).data?.plugins.find((p) => p.id === plugin.id);
  const change = useSwitchPlugin(slug);
  const enabled = state?.enabled ?? false;
  return (
    <li className="plugin-project" data-testid={`plugin-switch-${plugin.id}-${slug}`}>
      {isAdmin ? (
        <Field
          control="checkbox"
          label={name}
          checked={enabled}
          disabled={state === undefined || change.isPending}
          onChange={(e) =>
            change.mutate(
              { id: plugin.id, enabled: e.target.checked, revision: state?.revision ?? 0 },
              {
                onSuccess: (saved) => toast(t(saved.enabled ? "plugins.switchedOn" : "plugins.switchedOff", { plugin: plugin.title, project: name })),
                onError: (error) => toast(error instanceof ApiError ? error.message : t("plugins.switchFailed")),
              },
            )
          }
        />
      ) : (
        <>
          <span>{name}</span>
          <Chip>{t(enabled ? "plugins.on" : "plugins.off.chip")}</Chip>
        </>
      )}
    </li>
  );
}

/* What a plugin brings, each count in its own singular or plural ("1 project tab, 2 ticket cards"). */
function Contributes({ tabs, cards }: { tabs: number; cards: number }) {
  const { t } = useT();
  const tabText = tabs === 1 ? t("plugins.contributes.tab.one") : t("plugins.contributes.tab.other", { n: tabs });
  const cardText = cards === 1 ? t("plugins.contributes.card.one") : t("plugins.contributes.card.other", { n: cards });
  return <>{tabText}, {cardText}</>;
}

export default function SettingsPluginsPage() {
  const { t } = useT();
  const plugins = usePlugins();
  const projects = useProjectsAuthed().data?.projects ?? [];
  const list = plugins.data?.plugins ?? [];
  const { isAdmin } = useSession();
  const keyState = plugins.data?.secretsKey ?? "missing";
  return (
    <div data-testid="settings-plugins">
      <p className="page-sub plugin-intro">{t("plugins.intro")}</p>
      {plugins.isPending ? null : list.length === 0 ? (
        <Card>
          <Card.Body>
            <p data-testid="plugins-none">{t("plugins.none")}</p>
          </Card.Body>
        </Card>
      ) : (
        list.map((plugin) => (
          <Card key={plugin.id} as="section" aria-labelledby={`plugin-${plugin.id}-title`} data-testid={`plugin-${plugin.id}`}>
            <Card.Header
              title={plugin.title}
              titleId={`plugin-${plugin.id}-title`}
              action={<Chip>{t("plugins.version", { version: plugin.version })}</Chip>}
            />
            <Card.Body>
              <p className="muted">
                <Contributes tabs={plugin.contributes.projectTabs.length} cards={plugin.contributes.ticketCards.length} />
              </p>
              <ul className="plugin-projects" aria-label={t("plugins.projects", { plugin: plugin.title })}>
                {projects.map((p) => (
                  <ProjectSwitch key={p.slug} plugin={plugin} slug={p.slug} name={p.name} />
                ))}
              </ul>
              <PluginSecrets plugin={plugin} admin={isAdmin} keyState={keyState} />
            </Card.Body>
          </Card>
        ))
      )}
    </div>
  );
}
