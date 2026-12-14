/* The settings sections in one place: a new section is one entry here, one page and one route in routes.tsx. */
import type { IconName } from "../Icon";

export interface SettingsSection {
  key: string;
  /** i18n key of the menu label. */
  label: string;
  path: string;
  icon: IconName;
  adminOnly: boolean;
  /** Shown only when the API says it is the desktop app's (GET /api/auth/me: `desktop`). */
  desktopOnly?: boolean;
}

export const SETTINGS_SECTIONS: readonly SettingsSection[] = [
  { key: "profile", label: "settings.section.profile", path: "/settings/profile", icon: "user", adminOnly: false },
  { key: "notifications", label: "settings.section.notifications", path: "/settings/notifications", icon: "bell", adminOnly: false },
  { key: "general", label: "settings.section.general", path: "/settings/general", icon: "settings", adminOnly: true },
  { key: "users", label: "settings.section.users", path: "/settings/users", icon: "users", adminOnly: true },
  { key: "features", label: "settings.section.features", path: "/settings/features", icon: "spark", adminOnly: true },
  { key: "agents", label: "settings.section.agents", path: "/settings/agents", icon: "bot", adminOnly: true },
  { key: "projects", label: "settings.section.projects", path: "/settings/projects", icon: "folder", adminOnly: false },
  { key: "plugins", label: "settings.section.plugins", path: "/settings/plugins", icon: "spark", adminOnly: false },
  { key: "computers", label: "settings.section.computers", path: "/settings/computers", icon: "terminal", adminOnly: true },
  { key: "jobs", label: "settings.section.jobs", path: "/settings/jobs", icon: "terminal", adminOnly: true, desktopOnly: true },
  { key: "setup", label: "settings.section.setup", path: "/settings/setup", icon: "check", adminOnly: true },
];
