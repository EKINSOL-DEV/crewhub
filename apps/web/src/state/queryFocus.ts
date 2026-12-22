import { focusManager } from "@tanstack/react-query";
import { inApp, subscribeApp } from "./appBridge";

// TanStack treats every visible window as active. Let only the foreground
// browser window run periodic queries. Keep the desktop app's own lifecycle.
let windowSwitch = false;

// A switch between visible windows should resume the timers without also
// refetching every stale query. Returning from a hidden tab keeps normal refresh.
export const refreshOnFocus = () => !windowSwitch;

export function manageQueryFocus(): () => void {
  const update = () => {
    if (inApp() || document.hidden) {
      windowSwitch = false;
      focusManager.setFocused(undefined);
    } else if (document.hasFocus()) {
      focusManager.setFocused(undefined);
    } else {
      focusManager.setFocused(false);
    }
  };
  const blur = () => {
    if (inApp() || document.hidden) return;
    windowSwitch = true;
    focusManager.setFocused(false);
  };
  // A window can open behind another one without ever receiving a blur.
  windowSwitch = !inApp() && !document.hidden && !document.hasFocus();
  const unsubscribe = subscribeApp(update);
  window.addEventListener("blur", blur);
  window.addEventListener("focus", update);
  document.addEventListener("visibilitychange", update);
  update();
  return () => {
    unsubscribe();
    window.removeEventListener("blur", blur);
    window.removeEventListener("focus", update);
    document.removeEventListener("visibilitychange", update);
    windowSwitch = false;
    focusManager.setFocused(undefined);
  };
}
