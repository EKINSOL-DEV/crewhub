/* The New project wizard on a phone (CL-474 slice 8c): the wizard is already one column; the page header it repeats ("Settings · Projects", the title, the sub line) goes and the
   app bar names the page. The steps, the checks and the one create request are the desktop's. */
import { useT } from "../../i18n";
import { NO_ACTION, useAppBar } from "../appbar";

export function NewProjectBar() {
  const { t } = useT();
  useAppBar({ title: t("wizard.title"), action: NO_ACTION }); // CL-610.10: no New ticket button in the wizard
  return null;
}
