/* /settings itself: the index of groups on a phone (CL-474), and on a wider screen what it always was, the first page (the profile). */
import { Navigate } from "react-router-dom";
import { SettingsIndexPhone } from "../mobile/pages/Settings";
import { usePageLayout } from "../mobile/layout";

export default function SettingsIndexPage() {
  return usePageLayout() ? <SettingsIndexPhone /> : <Navigate to="/settings/profile" replace />;
}
