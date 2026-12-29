/* /settings/plugins (CL-259): the plugins built into this installation, and per project whether each is ON. Installing is a
   deploy (nothing here installs); a human admin switches a plugin on or off per project, everyone else sees the state.
   Made of primitives only: a Card per plugin, a Field (checkbox variant, a switch) per project, a Chip for the state. */
import "../plugins/plugins.css";
import { useT } from "../i18n";
import { ApiError } from "../api/client";
import { useProjectsAuthed } from "../components/board/queries";
import { Button, Card, Chip, Field } from "../components/primitives";
import { useToast } from "../components/Toast";
import { CheckTrouble } from "../plugins/CheckTrouble";
import { KeptSecrets } from "../plugins/KeptSecrets";
import { Listening, useListening } from "../plugins/Listening";
import { PluginSecrets } from "../plugins/PluginSecrets";
import { PluginSettings } from "../plugins/PluginSettings";
import { PluginReviews, projectLabel } from "../plugins/PluginReviews";
import { usePlugins, useSwitchPlugin } from "../api/plugins";
import type { LeftOutPlugin, PluginOut } from "../plugins/types";
import { useSession } from "../state/session";

function ProjectSwitch({ plugin, slug, name }: { plugin: PluginOut; slug: string; name: string }) {
  const { t } = useT();
  const { isAdmin } = useSession();
  const { toast } = useToast();
  const state = usePlugins(slug).data?.plugins.find((p) => p.id === plugin.id);
  const change = useSwitchPlugin(slug);
  const enabled = state?.enabled ?? false;
  const write = (on: boolean, listens: boolean) =>
    change.mutate(
      { id: plugin.id, enabled: on, revision: state?.revision ?? 0, listens },
      {
        onSuccess: (saved) => toast(t(saved.enabled ? "plugins.switchedOn" : "plugins.switchedOff", { plugin: plugin.title, project: name })),
        onError: (error) => toast(error instanceof ApiError ? error.message : t("plugins.switchFailed")),
      },
    );
  const asked = useListening(state, enabled, write);
  return (
    <li className="plugin-project" data-testid={`plugin-switch-${plugin.id}-${slug}`}>
      {isAdmin ? (
        <Field
          control="checkbox"
          label={name}
          checked={enabled}
          disabled={state === undefined || change.isPending}
          onChange={(e) => asked.toggle(e.target.checked)}
        />
      ) : (
        <>
          <span>{name}</span>
          <Chip>{t(enabled ? "plugins.on" : "plugins.off.chip")}</Chip>
        </>
      )}
      <Listening asked={asked} admin={isAdmin} busy={change.isPending} testId={`plugin-listening-${plugin.id}-${slug}`} />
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

/* The reasons whose own text leaves a fact out (which plugin, which versions): the server's sentence says it. */
const WITH_DETAILS: readonly LeftOutPlugin["reason"][] = ["prefix_overlap", "hook_version", "sdk_version", "check_not_allowed"];

/* The reasons whose answer is a new name: the plugin does not come back under this one, so its data stays with the old name. */
const NEEDS_NEW_NAME: readonly LeftOutPlugin["reason"][] = ["reserved_id", "prefix_overlap"];

const SHOWN_NAMES = 5;

/* CL-915: installed and not running, because it no longer fits this version. It has no switch and no secrets here: nothing of it runs. */
function LeftOutCard({ plugin, all }: { plugin: LeftOutPlugin; all: readonly LeftOutPlugin[] }) {
  const { t } = useT();
  const { isAdmin } = useSession();
  const named = (id = "") => all.find((p) => p.id === id)?.title ?? id; /* the title its own card has */
  const words = { id: plugin.id, prefix: `p_${plugin.id.replace(/-/g, "_")}_`, needs: named(plugin.chain[0]), root: named(plugin.chain[plugin.chain.length - 1]) };
  const { strange } = plugin; /* a folder of crewhub itself with something in it that does not belong there: that is all to repair */
  const names = strange.slice(0, SHOWN_NAMES).map((name) => `plugins/${plugin.id}/${name}`).join(", ");
  const why = strange.length === 0 ? plugin.reason : strange.length > SHOWN_NAMES ? "strange.more" : "strange";
  const help = strange.length === 0 ? plugin.reason : "strange";
  const keepsName = strange.length > 0 || !NEEDS_NEW_NAME.includes(plugin.reason);
  return (
    <Card as="section" aria-labelledby={`plugin-${plugin.id}-title`} data-testid={`plugin-left-out-${plugin.id}`}>
      <Card.Header title={plugin.title} titleId={`plugin-${plugin.id}-title`} action={<Chip tone="warn">{t("plugins.leftOut.chip")}</Chip>} />
      <Card.Body className="stack">
        <p>{t(`plugins.leftOut.why.${why}`, { ...words, names, count: strange.length - SHOWN_NAMES })}</p>
        <p>{t(`plugins.leftOut.help.${help}`, words)}</p>
        {isAdmin ? null : <p>{t("plugins.leftOut.askAdmin")}</p>}
        {WITH_DETAILS.includes(plugin.reason) ? <p className="hint">{t("plugins.leftOut.details", { message: plugin.message })}</p> : null}
        <p className="muted">{t(keepsName ? "plugins.leftOut.kept" : "plugins.leftOut.keptOldName", { version: plugin.version })}</p>
      </Card.Body>
    </Card>
  );
}

/* Folders with nothing in them: no plugin, so nothing of it is shown elsewhere. The server names them to an admin only. */
function EmptyFolders({ names }: { names: readonly string[] }) {
  const { t } = useT();
  if (names.length === 0) return null;
  return (
    <Card as="section" aria-labelledby="plugins-empty-title" data-testid="plugins-empty-folders">
      <Card.Header title={t("plugins.empty.title")} titleId="plugins-empty-title" />
      <Card.Body className="stack">
        <p>{t("plugins.empty.intro")}</p>
        <ul aria-labelledby="plugins-empty-title">{names.map((name) => <li key={name}>{`plugins/${name}`}</li>)}</ul>
      </Card.Body>
    </Card>
  );
}

export default function SettingsPluginsPage() {
  const { t } = useT();
  const plugins = usePlugins();
  const projectList = useProjectsAuthed();
  const projects = projectList.data?.projects ?? [];
  const list = plugins.data?.plugins ?? [];
  const leftOut = plugins.data?.leftOut ?? [];
  const { isAdmin } = useSession();
  const keyState = plugins.data?.secretsKey ?? "missing";
  return (
    <div data-testid="settings-plugins">
      <p className="page-sub plugin-intro">{t("plugins.intro")}</p>
      <CheckTrouble />
      {leftOut.map((plugin) => (
        <LeftOutCard key={plugin.id} plugin={plugin} all={leftOut} />
      ))}
      <EmptyFolders names={plugins.data?.emptyFolders ?? []} />
      {plugins.isError || projectList.isError ? (
        <div className="cluster">
          <p role="alert">{t("plugins.loadFailed")}</p>
          <Button disabled={plugins.isFetching || projectList.isFetching} onClick={() => {
            if (plugins.isError) void plugins.refetch();
            if (projectList.isError) void projectList.refetch();
          }}>{t("pageError.reload")}</Button>
        </div>
      ) : isAdmin && plugins.data?.hasPluginReviews && <PluginReviews projects={projects.filter((p) => !p.archivedAt)} />}
      {!plugins.data || (list.length === 0 && leftOut.length > 0) ? null : list.length === 0 ? (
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
              {plugin.forAgents ? (
                <div data-testid={`plugin-for-agents-${plugin.id}`}>
                  <p>{t("plugins.forAgents", { version: plugin.version })}</p>
                  <blockquote>{plugin.forAgents}</blockquote>
                </div>
              ) : null}
              <ul className="plugin-projects" aria-label={t("plugins.projects", { plugin: plugin.title })}>
                {projects.map((p) => (
                  <ProjectSwitch key={p.slug} plugin={plugin} slug={p.slug} name={projectLabel(t, p)} />
                ))}
              </ul>
              <PluginSecrets plugin={plugin} admin={isAdmin} keyState={keyState} />
              {isAdmin && plugin.hasSettings ? <PluginSettings plugin={plugin} /> : null}
            </Card.Body>
          </Card>
        ))
      )}
      <KeptSecrets secrets={plugins.data?.keptSecrets ?? []} />
    </div>
  );
}
