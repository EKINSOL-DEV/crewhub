/* /p/:slug/x/:plugin/:tab (CL-259): the page of a project tab a plugin contributes. Header and tabs are the project's own; the
   body is the plugin's component in an error boundary. Where the plugin is off for the project the page says so (the tab is
   hidden, and the plugin's routes answer 409).
   CL-610.10: on a phone only its frame changes, as on Overview and a Milestone: the app bar with the section dropdown replaces the header and the tabs. */
import { useParams } from "react-router-dom";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { Card } from "../components/primitives";
import { useT } from "../i18n";
import { PluginBoundary } from "../plugins/PluginBoundary";
import { usePlugins } from "../api/plugins";
import { PLUGIN_WEB, usePluginSdk } from "../plugins/registry";
import { usePageLayout } from "../mobile/layout";
import { ProjectBarOnly } from "../mobile/ProjectBarOnly";
import "../components/board/board.css";

export default function PluginTabPage() {
  const { slug = "", plugin: id = "", tab: tabId = "" } = useParams();
  const { t } = useT();
  const phone = usePageLayout();
  const plugins = usePlugins(slug);
  const sdk = usePluginSdk(id);
  const plugin = plugins.data?.plugins.find((p) => p.id === id);
  const tab = PLUGIN_WEB[id]?.projectTabs?.find((x) => x.id === tabId && plugin?.contributes.projectTabs.includes(x.id));
  const View = tab?.Component;
  return (
    <main className="page" data-testid="page-plugin-tab">
      {phone ? <ProjectBarOnly slug={slug} current={`x/${id}/${tabId}`} /> : <ProjectTabs slug={slug} search="" current={`x/${id}/${tabId}`} />}
      {plugins.isPending ? null : View && plugin?.enabled ? (
        <PluginBoundary title={plugin.title}>
          <View sdk={sdk} slug={slug} />
        </PluginBoundary>
      ) : (
        <Card data-testid="plugin-off">
          <Card.Body>
            <p>{plugin ? t("plugins.off", { plugin: plugin.title }) : t("plugins.unknown")}</p>
          </Card.Body>
        </Card>
      )}
    </main>
  );
}
