/* The plugin SDK (CL-259, sdk 1): the ONE module a plugin's web part imports (`@crewhub/plugin-sdk`). It carries the five
   primitives, React and the query hooks (so a plugin never resolves its own copy), and the types of what a plugin contributes.
   A plugin's component gets `sdk` in its props: its words (`sdk.t`, keys relative to the plugin's own i18n/en.json) and the api
   helper bound to /api/plugins/<id>. A new need is a version of the SDK, never a reach into the app. */
import type { ComponentType } from "react";
import type { IconName } from "../components/Icon";

export { Button, Card, Chip, Field, Menu } from "../components/primitives";
export { useCallback, useEffect, useMemo, useRef, useState } from "react";
export { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";

export type SdkVars = Record<string, string | number>;

/** The api helper of one plugin: paths are relative to /api/plugins/<id> and start with a slash. Errors are the app's ApiError. */
export interface PluginApi {
  get: <T>(path: string) => Promise<T>;
  post: <T>(path: string, body?: unknown) => Promise<T>;
  put: <T>(path: string, body: unknown) => Promise<T>;
  del: <T>(path: string) => Promise<T>;
}

/** How the app writes a time (CL-715: the app's own rule, apps/web/src/lib/time.ts, behind it: a plugin never has a second copy). Every function gives a string in the app's words, English, 24-hour, in the reader's zone;
    `now` is the clock the plugin keeps fresh (the default is the moment of the call); a missing or bad time gives "". */
export interface PluginTime {
  /** How long ago, in a sentence: `just now`, `5m ago`, `3h ago`, `6d ago`; from 7 days `on 12 Nov` (`on 12 Nov 2025` when it is not this year). */
  ago: (iso: string | null | undefined, now?: number) => string;
  /** An exact moment: `18:00` when it is today, else `12 Nov, 18:00` (`12 Nov 2025, 18:00` when it is not this year). */
  moment: (iso: string | null | undefined, now?: number) => string;
  /** A moment ahead, in a sentence ("after ..."): `18:00` when it is today, `tomorrow 09:00`, else `Fri 13 Nov, 09:00`. */
  future: (iso: string | null | undefined, now?: number) => string;
}

export interface PluginSdk {
  id: string;
  t: (key: string, vars?: SdkVars) => string;
  api: PluginApi;
  time: PluginTime;
}

/** A project tab's component: where it is (`slug`) and the SDK. */
export interface ProjectTabProps {
  sdk: PluginSdk;
  slug: string;
}
/** A ticket card's component: the ticket (`ticketRef` = its key) and its project's slug. */
export interface TicketCardProps {
  sdk: PluginSdk;
  slug: string;
  ticketRef: string;
}

export interface ProjectTab {
  /** One of the manifest's contributes.projectTabs. */
  id: string;
  /** The tab's label: a key of the plugin's own i18n/en.json. */
  label: string;
  /** The tab's icon, a name of the app's own icon set (the sparkle when left out). */
  icon?: IconName;
  Component: ComponentType<ProjectTabProps>;
}
export interface TicketCard {
  /** One of the manifest's contributes.ticketCards. */
  id: string;
  /** Where the card sits on the ticket page: the main column (the default) or the side column, under the connections and above the properties (CL-521). On a phone both sit in Details. */
  place?: "main" | "side";
  Component: ComponentType<TicketCardProps>;
}

/** What `plugins/<id>/web/index.tsx` exports by default. */
export interface PluginWeb {
  projectTabs?: ProjectTab[];
  ticketCards?: TicketCard[];
}
