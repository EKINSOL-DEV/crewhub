/* The top-bar bell (CL-13): do not disturb for an hour / until tomorrow 08:00 / off, and the way to the settings.
   A Menu with an icon-only trigger; bell-off while do not disturb runs. */
import { useNavigate } from "react-router-dom";
import { useT } from "../i18n";
import { Icon } from "./Icon";
import { Menu, type MenuItem } from "./primitives";
import { useNotificationPrefs, usePatchNotifications } from "../api/me";
import { formatUntil, inOneHour, tomorrowMorning, useDndUntil } from "./settings/notifications";
import { useToast } from "./Toast";

export function NotificationsBell() {
  const { t } = useT();
  const navigate = useNavigate();
  const { toastError } = useToast();
  const prefs = useNotificationPrefs();
  const patch = usePatchNotifications();
  const until = useDndUntil(prefs.data);
  const setDnd = (to: Date | null) => patch.mutate({ dndUntil: to ? to.toISOString() : null }, { onError: toastError });
  const time = until ? formatUntil(t, until) : "";

  const items: MenuItem[] = [
    ...(until ? [{ group: t("notify.menu.dndOn", { time }) } as MenuItem] : []),
    { label: t("notify.dnd.hour"), value: "hour", icon: <Icon name="bell-off" size="sm" />, onSelect: () => setDnd(inOneHour()) },
    { label: t("notify.dnd.tomorrow"), value: "tomorrow", icon: <Icon name="bell-off" size="sm" />, onSelect: () => setDnd(tomorrowMorning()) },
    ...(until ? [{ label: t("notify.dnd.clear"), value: "off", icon: <Icon name="bell" size="sm" />, onSelect: () => setDnd(null) } as MenuItem] : []),
    { separator: true },
    { label: t("notify.menu.settings"), value: "settings", icon: <Icon name="settings" size="sm" />, onSelect: () => navigate("/settings/notifications") },
  ];
  return (
    <Menu
      align="end"
      name={t("topbar.notifications")}
      trigger={{
        label: t("topbar.notifications"),
        iconOnly: true,
        variant: "ghost",
        icon: <Icon name={until ? "bell-off" : "bell"} />,
        active: !!until,
        ariaLabel: until ? t("topbar.notificationsDnd", { time }) : t("topbar.notifications"),
      }}
      items={items}
      className="notify-bell"
    />
  );
}
