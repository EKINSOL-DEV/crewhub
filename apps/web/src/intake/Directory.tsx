/** The server names the projects with Intake on. Without any, no link, tab or page of Intake is shown. */
import { createContext, useContext, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import type { IntakeDirectoryOut, IntakeProjectOut } from "../api/types";
import type { intakeClient } from "../api/intake";
import { ApiError } from "../api/client";
import { useSession } from "../state/session";
import { visibleProjects } from "./navigation";

export type IntakeTransport = Parameters<typeof intakeClient>[1];
export type IntakeNotice = IntakeDirectoryOut["notices"][number];
type Directory = { personId: string; projects: IntakeProjectOut[]; send: IntakeTransport; loading: boolean; loaded: boolean; notices: IntakeNotice[] };
const Context = createContext<Directory | null>(null);
export const IntakeAccess = createContext<IntakeProjectOut | null>(null);

export function useDirectory() {
  return useContext(Context);
}

export function useIntakeProject(slug: string) {
  return useDirectory()?.projects.find((project) => project.slug === slug);
}

export function DirectoryProvider({ children, send }: { children: ReactNode; send: IntakeTransport }) {
  const { principal, status, error } = useSession();
  const viewer = status === "authed" && principal?.kind === "user" && !error ? principal : null;
  const query = useQuery({
    queryKey: ["intake-navigation", viewer?.id, viewer?.restricted, viewer?.role, viewer?.isOwner],
    enabled: viewer !== null,
    queryFn: () => send<IntakeDirectoryOut>("GET", "/api/intake"),
    staleTime: 0,
    gcTime: 0,
    refetchInterval: 60_000,
    refetchIntervalInBackground: viewer?.restricted === true, // their notices come with it: they have no stream
  });
  // A refresh that failed or came late says nothing about the projects: their tabs stay. A refusal does
  const refused = query.error instanceof ApiError && (query.error.status === 401 || query.error.status === 403);
  const projects = viewer && query.data && !refused ? visibleProjects(viewer, query.data) : [];
  const value = viewer ? { personId: viewer.id, projects, send, loading: query.isPending, loaded: query.isSuccess, notices: projects.length ? query.data?.notices ?? [] : [] } : null;
  return <Context.Provider value={value}>{children}</Context.Provider>;
}
