/* The ticket cards of the plugins that are ON for the ticket's project (CL-259): on the desktop page and in the phone's
   Details section alike. Each sits in its own error boundary. The card is rendered straight into the page's column (no wrapper element): the kit's rule
   `.card + .card` then spaces it from the card before it, as it does any Card (CL-278). */
import { Fragment } from "react";
import { PanelFold } from "../components/ticket/panelFold";
import { PluginBoundary } from "./PluginBoundary";
import { useEnabledPlugins } from "../api/plugins";
import { PLUGIN_WEB, usePluginSdk } from "./registry";
import type { PluginOut } from "./types";
import type { TicketCard } from "./sdk";

function CardHost({ plugin, card, slug, ticketRef }: { plugin: PluginOut; card: TicketCard; slug: string; ticketRef: string }) {
  const sdk = usePluginSdk(plugin.id);
  const View = card.Component;
  return (
    <PluginBoundary title={plugin.title}>
      <View sdk={sdk} slug={slug} ticketRef={ticketRef} />
    </PluginBoundary>
  );
}

/** `place` picks the cards of one column: a card that does not say where it sits is in the main column. `foldable` (the desktop's side column, CL-525) lets the person
    fold each card; the fold is remembered per person under `plugin:<plugin id>:<card id>`. */
export function PluginTicketCards({ slug, ticketRef, place, foldable = false }: { slug: string; ticketRef: string; place: "main" | "side"; foldable?: boolean }) {
  const enabled = useEnabledPlugins(slug);
  return (
    <>
      {enabled.flatMap((plugin) =>
        (PLUGIN_WEB[plugin.id]?.ticketCards ?? [])
          .filter((c) => plugin.contributes.ticketCards.includes(c.id) && (c.place ?? "main") === place)
          .map((c) => {
            const host = <CardHost plugin={plugin} card={c} slug={slug} ticketRef={ticketRef} />;
            return foldable ? <PanelFold key={`${plugin.id}/${c.id}`} panel={`plugin:${plugin.id}:${c.id}`}>{host}</PanelFold> : <Fragment key={`${plugin.id}/${c.id}`}>{host}</Fragment>;
          }),
      )}
    </>
  );
}
