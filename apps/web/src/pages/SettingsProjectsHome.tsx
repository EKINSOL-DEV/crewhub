/* /settings/projects: today's page for admins (Project Settings); a member has no project administration, so the section opens at the project types they may read (CL-369 part 2). */
import { Navigate } from "react-router-dom";
import { useSession } from "../state/session";
import SettingsProjectsPage from "./SettingsProjects";

export default function SettingsProjectsHome() {
  const { isAdmin } = useSession();
  return isAdmin ? <SettingsProjectsPage /> : <Navigate to="/settings/projects/section/types" replace />;
}
